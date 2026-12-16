"""Health check: is every part of Kitchen working, and if not, what exactly to do about it.

Each check returns one result: status "ok", "warn" (works, but something is off), "fail" (a part is not working)
or "skip" (not set up, so nothing to check). Results never contain anything that was said.

`quick` checks only read files and settings, so the watchdog can run them every few minutes. The full check also
listens to the microphone for two seconds and makes one tiny call to confirm the Anthropic key works."""
from __future__ import annotations

import importlib
import json
import os
import shutil
import subprocess
import sys
import time

from . import state as ST
from .config import data_path, get_api_key, in_window

OK, WARN, FAIL, SKIP = "ok", "warn", "fail", "skip"
TASKS = ["Kitchen Capture", "Kitchen Dashboard", "Kitchen Analyze", "Kitchen Remind", "Kitchen Watchdog"]
PACKAGES = [("faster_whisper", "speech to text"), ("sounddevice", "microphone"), ("onnxruntime", "speech models"),
            ("sherpa_onnx", "voice recognition"), ("fastembed", "local learning"), ("anthropic", "Claude"),
            ("keyring", "Windows Credential Manager"), ("sklearn", "local learning"), ("numpy", "audio")]


def _r(id_: str, name: str, status: str, detail: str, fix: str = "", action: str = "") -> dict:
    """action names a button the dashboard can show next to the problem (restart, setkey, ...)."""
    return {"id": id_, "name": name, "status": status, "detail": detail, "fix": fix, "action": action}


# ------------------------------------------------------------------------------------------ individual checks
def check_python() -> dict:
    v = sys.version_info
    if (3, 11) <= v[:2] <= (3, 13):
        return _r("python", "Python", OK, f"Python {v.major}.{v.minor}.{v.micro}, Kitchen's own copy.")
    return _r("python", "Python", FAIL, f"Running on Python {v.major}.{v.minor}, which the speech libraries don't support.",
              "Run the Kitchen installer again. It brings its own Python 3.12 and ignores any other Python you have.")


def check_packages(importer=importlib.import_module) -> dict:
    missing = []
    for mod, what in PACKAGES:
        try:
            importer(mod)
        except Exception as e:  # OSError too: a library can be installed but its DLL missing
            missing.append(f"{mod} ({what}): {type(e).__name__}")
    if not missing:
        return _r("packages", "Installed parts", OK, f"All {len(PACKAGES)} parts load.")
    return _r("packages", "Installed parts", FAIL, "Can't load " + "; ".join(missing) + ".",
              "Run the Kitchen installer again (or double-click Kitchen.bat), which repairs the installed parts.")


def check_storage(cfg: dict) -> dict:
    d = cfg["general"]["data_dir"]
    try:
        p = data_path(cfg, ".write-test")
        p.write_text("ok", encoding="utf-8")
        p.unlink()
    except OSError as e:
        return _r("storage", "Data folder", FAIL, f"Can't write to {d}: {e}.", "Check the folder exists and isn't read-only.")
    free = shutil.disk_usage(d).free / 1e9
    if free < 1:
        return _r("storage", "Data folder", WARN, f"Only {free:.1f} GB free on the disk.",
                  "Free up some space. Kitchen needs a little room for its database and backups.")
    return _r("storage", "Data folder", OK, f"{d} ({free:.0f} GB free).")


def check_models(cfg: dict) -> dict:
    problems = []
    try:
        from faster_whisper.utils import download_model

        download_model(cfg["capture"]["whisper_model"], local_files_only=True)
    except Exception:
        problems.append(f"speech model ({cfg['capture']['whisper_model']})")
    if not data_path(cfg, "models", cfg["speakers"]["model_file"]).exists():
        problems.append("voice recognition model")
    if not problems:
        return _r("models", "Speech models", OK, "Downloaded and ready.")
    return _r("models", "Speech models", FAIL, "Not downloaded yet: " + ", ".join(problems) + ".",
              "Connect to the internet and run the Kitchen installer again, or run: kitchen warmup")


def check_key(cfg: dict, deep: bool = False, client_factory=None) -> dict:
    if cfg["analysis"]["backend"] == "ollama" and cfg["fridge"]["backend"] == "ollama":
        return _r("key", "Anthropic API key", SKIP, "Not needed: the local model does all the thinking.")
    key = get_api_key()
    if not key:
        return _r("key", "Anthropic API key", FAIL, "No key saved, so suggestions can't be worked out yet.",
                  "Create a key at console.anthropic.com (add a few dollars of credit), then paste it on the Health page or run: kitchen setkey", "setkey")
    if not deep:
        return _r("key", "Anthropic API key", OK, "Saved in Windows Credential Manager.")
    try:
        if client_factory is None:
            import anthropic

            client_factory = lambda k: anthropic.Anthropic(api_key=k, max_retries=1, timeout=20)  # noqa: E731
        client_factory(key).models.list(limit=1)
    except Exception as e:
        name = type(e).__name__
        if "Authentication" in name or "PermissionDenied" in name:
            return _r("key", "Anthropic API key", FAIL, "Anthropic refused the saved key. It may have been deleted or mistyped.",
                      "Make a new key at console.anthropic.com and paste it on the Health page.", "setkey")
        return _r("key", "Anthropic API key", WARN, f"Couldn't reach Anthropic to test the key ({name}).",
                  "Check the internet connection. The key itself is saved.")
    return _r("key", "Anthropic API key", OK, "Saved, and Anthropic accepts it.")


def check_ollama(cfg: dict, fetch=None) -> dict:
    a = cfg["analysis"]
    uses = a["backend"] == "ollama" or (a["backend"] == "auto" and data_path(cfg, "filter.joblib").exists())
    if not uses:
        return _r("ollama", "Local model (Ollama)", SKIP, "Not in use yet. Claude does the thinking for now.")
    import urllib.request

    fetch = fetch or (lambda url: urllib.request.urlopen(url, timeout=3).read())
    try:
        tags = json.loads(fetch(a["ollama_url"].rstrip("/") + "/api/tags"))
    except Exception:
        st = FAIL if a["backend"] == "ollama" else WARN
        return _r("ollama", "Local model (Ollama)", st, "Ollama isn't running, so Claude is used instead."
                  if st == WARN else "Ollama isn't running, and it's set to do all the thinking.",
                  "Start Ollama, or install it from ollama.com.")
    names = [m.get("name", "") for m in tags.get("models", [])]
    if not any(n == a["ollama_model"] or n.startswith(a["ollama_model"] + ":") for n in names):
        return _r("ollama", "Local model (Ollama)", WARN, f"Ollama runs, but the model {a['ollama_model']} isn't downloaded.",
                  f"In PowerShell run: ollama pull {a['ollama_model']}")
    return _r("ollama", "Local model (Ollama)", OK, f"Running with {a['ollama_model']}.")


def _should_listen(cfg: dict, con, now: float) -> tuple[bool, str]:
    from . import away
    from .capture import is_paused

    if away.active(con, now):
        return False, "away mode is on"
    if is_paused(cfg):
        return False, "listening is paused"
    if not in_window(cfg["capture"]["active_hours"], now):
        return False, "outside listening hours"
    return True, ""


def check_listener(cfg: dict, con, now: float | None = None) -> dict:
    now = now if now is not None else time.time()
    st = ST.read_state(cfg)
    alive = ST.listener_alive(st, now, stale_s=90)
    should, why = _should_listen(cfg, con, now)
    if alive:
        if st.get("listening"):
            return _r("listener", "Listening", OK, "The listener is running and hearing the kitchen.")
        return _r("listener", "Listening", OK, f"The listener is running, and quiet because {why or st.get('reason', 'it was told to')}.")
    err = st.get("error")
    last = f" Last heard from {_ago(now - st['ts'])}." if st.get("ts") else ""
    if err:
        detail = f"The listener stopped with an error: {err}.{last}"
        fix = ("Check the microphone is plugged in and allowed: Windows Settings > Privacy > Microphone > "
               "let desktop apps use it. Then press Restart." if "mic" in err.lower() or "device" in err.lower()
               or "portaudio" in err.lower() else "Press Restart. If it keeps stopping, send the log file for a fix.")
        return _r("listener", "Listening", FAIL, detail, fix, "restart")
    if not should:
        return _r("listener", "Listening", WARN, f"The listener isn't running, but {why}, so nothing is missed right now.{last}",
                  "Press Restart, or it restarts on its own within a few minutes.", "restart")
    return _r("listener", "Listening", FAIL, "The listener isn't running." + last,
              "Press Restart. The watchdog also tries on its own every 5 minutes.", "restart")


def check_microphone(cfg: dict, sd=None, seconds: float = 2.0) -> dict:
    try:
        sd = sd or importlib.import_module("sounddevice")
        devs = sd.query_devices()
    except Exception as e:
        return _r("mic", "Microphone", FAIL, f"Can't talk to the sound system: {type(e).__name__}.",
                  "Run the Kitchen installer again.")
    inputs = [d for d in devs if d.get("max_input_channels", 0) > 0]
    if not inputs:
        return _r("mic", "Microphone", FAIL, "No microphone found.",
                  "Plug in a microphone, or check Windows Settings > System > Sound > Input.")
    want = cfg["capture"]["device"]
    if want and not any(want.lower() in d.get("name", "").lower() for d in inputs):
        return _r("mic", "Microphone", FAIL, f'The chosen microphone "{want}" isn\'t connected.',
                  "Plug it back in, or clear capture.device in the settings to use the default microphone.")
    try:
        import numpy as np

        rec = sd.rec(int(seconds * 16000), samplerate=16000, channels=1, dtype="float32", device=want or None)
        sd.wait()
        rms = float(np.sqrt(np.mean(np.square(rec))))
    except Exception as e:
        return _r("mic", "Microphone", FAIL, f"The microphone wouldn't open: {e}.",
                  "Windows Settings > Privacy > Microphone: turn on 'Let desktop apps access your microphone'.")
    if rms < 1e-5:
        return _r("mic", "Microphone", FAIL, "The microphone opened but heard complete silence.",
                  "It's probably muted, or blocked in Windows Settings > Privacy > Microphone (desktop apps).")
    if rms < 0.0015:
        return _r("mic", "Microphone", WARN, "The microphone works but heard very little. Speech may be missed.",
                  "Turn up the input level in Windows Sound settings, or move the mic closer to where people talk.")
    return _r("mic", "Microphone", OK, f"Working ({len(inputs)} found, level {rms:.3f}).")


def check_phone(cfg: dict, con, now: float | None = None) -> dict:
    from . import phone

    now = now if now is not None else time.time()
    phones = phone.devices(con) if cfg["phone"]["enabled"] else []
    ntfy = bool(cfg["ntfy"]["topic"]) and cfg["phone"]["delivery"] != "app"
    if not phones and not ntfy:
        return _r("phone", "Phone notifications", FAIL, "No phone is paired, so suggestions only reach the dashboard.",
                  "Open the Phone page, make a pairing code, and type it into the Kitchen app on your phone.")
    if phones:
        fresh = [p for p in phones if now - p["last_seen"] < 30 * 60]
        if not fresh:
            newest = max(p["last_seen"] for p in phones)
            return _r("phone", "Phone notifications", WARN,
                      f"{len(phones)} phone(s) paired, but none has checked in {'for ' + _ago(now - newest).replace(' ago', '') if newest else 'yet'}.",
                      "Open the Kitchen app on your phone. If it says it can't connect, check the address on the Phone page, "
                      "and that 'Allow background running' is on.")
        return _r("phone", "Phone notifications", OK, f"{len(fresh)} of {len(phones)} phone(s) connected in the last 30 minutes.")
    return _r("phone", "Phone notifications", OK, "Sending through the ntfy app.")


def check_dashboard(cfg: dict, probe=None) -> dict:
    import socket

    port = cfg["ui"]["port"]

    def default_probe() -> bool:
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            return True

    try:
        (probe or default_probe)()
    except OSError:
        return _r("dashboard", "Dashboard", FAIL, "The dashboard isn't running.",
                  "Double-click the Kitchen icon. The watchdog also starts it again within 5 minutes.")
    return _r("dashboard", "Dashboard", OK, f"Running on this computer (port {port}).")


def check_analysis(cfg: dict, con, now: float | None = None) -> dict:
    from .db import kv_get

    now = now if now is not None else time.time()
    last = float(kv_get(con, "last_analyze") or 0)
    err = kv_get(con, "last_analyze_error") or ""
    if err:
        return _r("analysis", "Suggestion checks", FAIL, f"The last check failed: {err}",
                  "If it mentions the key or credit, check console.anthropic.com. Otherwise send the log for a fix.")
    if not last:
        return _r("analysis", "Suggestion checks", WARN, "No check has run yet. They run at 9:00, 13:00 and 18:00.",
                  "Nothing to do if Kitchen was only just installed.")
    if now - last > 26 * 3600:
        return _r("analysis", "Suggestion checks", WARN, f"The last check ran {_ago(now - last)}. They should run three times a day.",
                  "The laptop may have been asleep or off. Keep it plugged in and awake.")
    return _r("analysis", "Suggestion checks", OK, f"Last check {_ago(now - last)}.")


def check_tv(cfg: dict, tester=None) -> dict:
    if not cfg["tv"]["sources"]:
        return _r("tv", "TV awareness", SKIP, "No TV added.")
    if tester is None:
        from .tv import TvMonitor

        tester = lambda: [(s, r) for s, r in TvMonitor(cfg).poll_once()]  # noqa: E731
    try:
        res = tester()
    except Exception as e:
        return _r("tv", "TV awareness", WARN, f"Couldn't check the TV: {type(e).__name__}.", "Use Devices > Check the TV now.")
    bad = [(s.get("name") or s.get("type")) for s, r in res if r.on is None]
    if bad:
        return _r("tv", "TV awareness", WARN, "Can't read: " + ", ".join(bad) + ".",
                  "Check the device is on the same Wi-Fi and its address hasn't changed (Devices page).")
    return _r("tv", "TV awareness", OK, f"{len(res)} source(s) answering.")


def check_tasks(run=None) -> dict:
    if os.name != "nt" and run is None:
        return _r("tasks", "Background tasks", SKIP, "Only on Windows.")
    ps = ("Get-ScheduledTask -TaskName 'Kitchen *' -ErrorAction SilentlyContinue | "
          "ForEach-Object { $i = $_ | Get-ScheduledTaskInfo; "
          "[pscustomobject]@{name=$_.TaskName; state=[string]$_.State; result=$i.LastTaskResult} } | ConvertTo-Json -Compress")

    def default_run() -> str:
        p = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=30,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return p.stdout

    try:
        out = (run or default_run)().strip()
        rows = json.loads(out) if out else []
    except Exception as e:
        return _r("tasks", "Background tasks", WARN, f"Couldn't read the scheduled tasks ({type(e).__name__}).")
    rows = [rows] if isinstance(rows, dict) else rows
    have = {r["name"]: r for r in rows}
    missing = [t for t in TASKS if t not in have]
    if missing:
        return _r("tasks", "Background tasks", FAIL, "Missing: " + ", ".join(missing) + ".",
                  "Run the Kitchen installer again. It recreates them.")
    off = [n for n, r in have.items() if r["state"] == "Disabled"]
    if off:
        return _r("tasks", "Background tasks", FAIL, "Turned off in Task Scheduler: " + ", ".join(off) + ".",
                  "Open Task Scheduler, find them under Task Scheduler Library, and choose Enable.")
    return _r("tasks", "Background tasks", OK, f"All {len(TASKS)} are set up.")


def _ago(s: float) -> str:
    if s < 90:
        return "just now"
    if s < 5400:
        return f"{round(s / 60)} minutes ago"
    if s < 2 * 86400:
        return f"{round(s / 3600)} hours ago"
    return f"{round(s / 86400)} days ago"


# ------------------------------------------------------------------------------------------ all together
def run(cfg: dict, con, deep: bool = False, now: float | None = None, from_dashboard: bool = False) -> dict:
    """quick (deep=False): no microphone test and no network calls to Anthropic. Safe to run every few minutes.
    from_dashboard: the dashboard itself is asking, so it is obviously running."""
    now = now if now is not None else time.time()
    checks = [check_python, check_packages, lambda: check_storage(cfg), lambda: check_models(cfg),
              lambda: check_key(cfg, deep), lambda: check_listener(cfg, con, now),
              lambda: check_analysis(cfg, con, now), lambda: check_phone(cfg, con, now),
              (lambda: _r("dashboard", "Dashboard", OK, "Running (you're looking at it).")) if from_dashboard
              else (lambda: check_dashboard(cfg)), check_tasks, lambda: check_ollama(cfg)]
    if deep:
        checks.insert(6, lambda: check_microphone(cfg))
        checks.append(lambda: check_tv(cfg))
    results = []
    for fn in checks:
        try:
            results.append(fn())
        except Exception as e:  # one broken check must never hide the others
            results.append(_r("error", "Check", WARN, f"A check itself failed: {type(e).__name__}: {e}"))
    worst = FAIL if any(r["status"] == FAIL for r in results) else WARN if any(r["status"] == WARN for r in results) else OK
    out = {"t": now, "deep": deep, "overall": worst, "results": results}
    save(cfg, out)
    return out


def save(cfg: dict, report: dict) -> None:
    p = data_path(cfg, "health.json")
    tmp = str(p) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(report, f)
    os.replace(tmp, p)


def load(cfg: dict) -> dict | None:
    try:
        with open(data_path(cfg, "health.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def summary(cfg: dict, running_dashboard: bool = False) -> dict:
    """For the Today page: how many problems the last check found."""
    rep = load(cfg)
    if not rep:
        return {"t": None, "fail": 0, "warn": 0}
    if running_dashboard:  # the dashboard is answering, whatever an older check said
        rep["results"] = [r for r in rep["results"] if r["id"] != "dashboard"]
    return {"t": rep["t"], "fail": sum(r["status"] == FAIL for r in rep["results"]),
            "warn": sum(r["status"] == WARN for r in rep["results"]),
            "first": next((r["name"] + ": " + r["detail"] for r in rep["results"] if r["status"] == FAIL), "")}
