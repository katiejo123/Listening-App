from __future__ import annotations

import copy
import datetime as dt
import os
import time
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

DEFAULTS = {
    "general": {
        "dry_run": False,  # practise mode: work out suggestions exactly as usual but send nothing to anyone's phone
        "data_dir": "",  # blank = %LOCALAPPDATA%\KitchenAssistant
        "model": "claude-sonnet-5-5",
    },
    "capture": {
        "device": "",  # blank = default microphone
        "whisper_model": "small.en",  # use base.en if the laptop struggles
        "language": "en",
        "active_hours": "06:00-22:00",  # nothing is recorded outside this window
        "min_rms": 0.008,
    },
    "analysis": {
        # "claude"  = always Claude
        # "ollama"  = always the local model
        # "auto"    = Claude until quality is proven, then local, with Claude spot-checks
        "backend": "auto",
        "ollama_model": "qwen2.5:7b",
        "ollama_url": "http://localhost:11434",
        "claude_audit_rate": 0.2,  # in auto mode, share of runs still done by Claude
        "daily_cap": 3,
        "per_run_max": 2,
        "notify_hours": "08:00-21:00",
        "retention_days": 7,
        "audit_rate": 0.05,  # share of non-matching chunks still checked (finds misses)
        "dedupe_days": 3,
        "max_chunks_per_run": 40,
        "extra_keywords": [],
    },
    "ntfy": {"server": "https://ntfy.sh", "topic": "", "feedback_topic": ""},
    # name -> private ntfy topic, one per household member (created by `kitchen enroll NAME`)
    "people": {},
    "google": {  # endpoints are settings only so tests can point at a local stand-in
        "auth_url": "https://accounts.google.com/o/oauth2/v2/auth",
        "token_url": "https://oauth2.googleapis.com/token",
        "revoke_url": "https://oauth2.googleapis.com/revoke",
        "userinfo_url": "https://openidconnect.googleapis.com/v1/userinfo",
        "tasks_base": "https://tasks.googleapis.com/tasks/v1",
        "calendar_base": "https://www.googleapis.com/calendar/v3",
    },
    "fridge": {
        "enabled": False,  # turn on from the dashboard's Fridge page once a camera is added
        "cameras": [],  # managed from the dashboard: {name, type = url | homeassistant | command, ...}
        # "claude" = always Claude, "ollama" = always the local vision model,
        # "auto"   = Claude reads every photo until the local model matches it, then local with Claude spot-checks
        "backend": "auto",
        "ollama_model": "qwen2.5vl:7b",  # any Ollama vision model; change it if you prefer another
        "graduate_agreement": 0.85,  # how closely the local model must match Claude's readings
        "graduate_min_audits": 15,  # over at least this many photos both read
        "audit_rate": 0.25,  # once local reads photos, share that Claude also reads (spot-check)
        "min_confidence": 0.7,
        "min_scan_gap_min": 10,  # door-open triggers closer together than this are ignored
        "settle_s": 20,  # wait this long after the door closes before taking the photo
        "max_scans_per_day": 12,
        "max_image_mb": 4,
        "suggest": True,  # turn "running low" readings into grocery suggestions
        "expiry_notify_days": 2,  # suggest using something up when its printed date is this close (0 = never)
        "estimate_shelf_life": True,  # no printed date: guess one from when the item showed up
        "trust_local_dates": False,  # dates read by the local model are ignored until you trust them (OCR is hard)
    },
    "lists": {
        "stores": [],  # stores you shop at, for example ["Costco", "Trader Joe's"]; more are learned as you use them
    },
    "ui": {
        "household": "",  # shown at the top of the dashboard, e.g. "The Parkers' kitchen"
        "port": 8765,
    },
    "tv": {
        # drop_unknown: while a TV is audible, only enrolled voices are stored; every other voice is treated as TV
        # flag_only:    store everything but mark it "[TV was on]" for the model
        # ignore:       TV awareness off
        "mode": "drop_unknown",
        "poll_s": 10,
        "combine": "any",  # TV counts as on if "any" (or "all") of the sources say so
        "stale_s": 120,  # if no source can be read for this long, assume the TV is off
        "sources": [],  # managed with `python -m kitchen tv add ...`
    },
    "commands": {
        "enabled": False,  # turned on by `kitchen wake set "your phrase"`
        "wake": "",  # any word or phrase you like
        "wake_aliases": [],  # extra spellings/mishearings that should also count
        "match_threshold": 0.8,  # how fuzzy the wake phrase match is (1.0 = exact)
        "who": "enrolled",  # "enrolled": only enrolled voices can command. "anyone": no voice check (not advised)
        "arm_seconds": 8,  # if the wake phrase is said alone, the next clip is taken as the command
        "max_per_minute": 6,
        "bias_whisper": False,  # hint the wake phrase to speech-to-text (try it if your phrase is misheard)
        "confirm": True,  # notify the speaker's phone with what was done
        "temp_min": 60, "temp_max": 80, "temp_step": 2,  # thermostat limits and the "warmer/cooler" step, in your Home Assistant's unit
        "devices": [],  # managed with `kitchen device add ...`; the TV comes from your TV sources
    },
    "phone": {  # the Kitchen Android app. It talks straight to this computer, with no third-party service in between.
        "enabled": False, "port": 8767,
        "url": "",  # the address the phone types in, like http://100.64.1.2:8767 (a Tailscale address works from anywhere)
        "delivery": "auto",  # auto: the app for anyone who has it, ntfy for anyone who doesn't. both | app | ntfy
        "keep_days": 14,
    },
    "speech": {  # spoken replies through the laptop speakers. Off by default.
        "enabled": False, "voice": "", "rate": 0, "volume": 80,  # rate -10..10 (Windows voices), volume 0..100
        "hours": "07:00-21:30",  # never speaks outside these times
        "suggestions": False,  # also read new suggestions aloud (never gifts or anything hidden from someone)
    },
    "shopping": {"predict": True},  # suggest restocking things you buy on a regular rhythm
    "briefing": {"enabled": False, "time": "07:30", "who": ""},  # one morning message; "who" = a name, blank = shared topic
    "digest": {"enabled": True},  # one short weekly summary, Sunday evening
    "away": {"devices": []},  # lights, plugs and blinds to move around while you're away
    "approvals": {  # PIN approval on your phone for locks, doors, garage, alarms, cameras and heat
        "enabled": False, "port": 8766, "base_url": "",  # base_url: how your phone reaches this computer, e.g. http://192.168.1.20:8766
        "expires_s": 120, "max_wrong": 3, "lockout_min": 15,
    },
    "speakers": {
        "enabled": True,  # only does anything once at least one voice is enrolled
        "model_file": "wespeaker_en_voxceleb_resnet34.onnx",
        "model_url": "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/"
        "wespeaker_en_voxceleb_resnet34.onnx",
        "match_threshold": 0.45,  # similarity needed to call a voice "Sam"
        "reject_threshold": 0.25,  # at or below this a voice is clearly not anyone enrolled: a guest
        "margin": 0.05,  # best match must beat the runner-up by this much
        "min_seconds": 1.5,  # shorter clips are too short to identify
        # "silent": guest voices are never stored, and when guests keep talking, nothing is stored at all
        # "drop_guest_only": guest voices are never stored, household voices still are
        # "label": everything is stored, guest voices tagged "guest"
        "guests": "silent",
        "guest_trigger": 3,  # this many guest-voice clips within guest_window_s starts a guest session
        "guest_window_s": 300,
        "guest_cooldown_s": 1200,  # stays quiet this long after the last guest voice
        "visitor_phrases": True,  # "nice to meet you" and similar also mark a visit, even without voice ID
    },
    "training": {
        "min_examples": 300,
        "min_per_class": 40,
        "min_auc": 0.85,
        "embedding_model": "BAAI/bge-small-en-v1.5",
    },
}


def _merge(base: dict, extra: dict) -> None:
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = v


def load() -> dict:
    cfg = copy.deepcopy(DEFAULTS)
    for name in ("config.toml", "config.local.toml"):
        p = ROOT / name
        if p.exists():
            _merge(cfg, tomllib.loads(p.read_text(encoding="utf-8")))
    d = os.environ.get("KITCHEN_DATA_DIR") or cfg["general"]["data_dir"]
    if not d:
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
        d = str(Path(base) / "KitchenAssistant")
    Path(d).mkdir(parents=True, exist_ok=True)
    cfg["general"]["data_dir"] = d
    return cfg


def data_path(cfg: dict, *parts: str) -> Path:
    return Path(cfg["general"]["data_dir"]).joinpath(*parts)


def get_secret(name: str) -> str | None:
    """Secrets (API key, Home Assistant token) live in Windows Credential Manager, not in files."""
    try:
        import keyring

        return keyring.get_password("kitchen-assistant", name)
    except Exception:
        return None


def set_secret(name: str, value: str) -> None:
    import keyring

    keyring.set_password("kitchen-assistant", name, value)


def get_api_key() -> str | None:
    return os.environ.get("ANTHROPIC_API_KEY") or get_secret("anthropic")


def set_api_key(key: str) -> None:
    set_secret("anthropic", key)


NAME_RE = r"[A-Za-z][A-Za-z0-9_-]{0,19}"


def ensure_person_topic(name: str) -> tuple[str, bool]:
    """Give a household member their own private ntfy topic (used to keep surprise gifts secret)."""
    import re
    import secrets

    if not re.fullmatch(NAME_RE, name):
        raise ValueError("Use a first name: letters, digits, - or _ (max 20), starting with a letter.")
    existing = load()["people"]
    for n, t in existing.items():
        if n.lower() == name.lower():
            return t, False
    topic = f"kitchen-{name.lower()}-" + secrets.token_urlsafe(14)
    p = ROOT / "config.local.toml"
    text = p.read_text(encoding="utf-8") if p.exists() else ""
    line = f'{name} = "{topic}"\n'
    if "[people]" in text:
        text = text.replace("[people]\n", "[people]\n" + line, 1)
    else:
        text = text.rstrip("\n") + ("\n\n" if text else "") + "[people]\n" + line
    p.write_text(text, encoding="utf-8")
    return topic, True


def _local_path() -> Path:
    return ROOT / "config.local.toml"


def set_local(table: str, key: str, value) -> None:
    """Set `key = value` inside [table] of config.local.toml, creating the table if needed."""
    import json
    import re

    p = _local_path()
    text = p.read_text(encoding="utf-8") if p.exists() else ""
    line = f"{key} = {json.dumps(value)}"
    lines = text.splitlines()
    start = next((i for i, l in enumerate(lines) if l.strip() == f"[{table}]"), None)
    if start is None:
        text = text.rstrip("\n") + ("\n\n" if text else "") + f"[{table}]\n{line}\n"
    else:
        end = start + 1
        while end < len(lines) and not lines[end].lstrip().startswith("["):
            end += 1
        for i in range(start + 1, end):
            if re.match(rf"\s*{re.escape(key)}\s*=", lines[i]):
                lines[i] = line
                break
        else:
            lines.insert(start + 1, line)
        text = "\n".join(lines) + "\n"
    p.write_text(text, encoding="utf-8")


def append_block(header: str, fields: dict) -> None:
    """Append a [[header]] array-of-tables entry to config.local.toml."""
    import json

    p = _local_path()
    text = p.read_text(encoding="utf-8") if p.exists() else ""
    body = "\n".join([f"[[{header}]]"] + [f"{k} = {json.dumps(v)}" for k, v in fields.items()]) + "\n"
    p.write_text(text.rstrip("\n") + ("\n\n" if text else "") + body, encoding="utf-8")


def remove_block(header: str, name: str) -> bool:
    """Remove the [[header]] entry whose `name` matches. Returns whether one was removed."""
    import re

    p = _local_path()
    if not p.exists():
        return False
    out, block, removed = [], None, False

    def flush() -> None:
        nonlocal block, removed
        if block is not None:
            if any(re.fullmatch(rf'\s*name\s*=\s*"{re.escape(name)}"\s*', l.rstrip("\n")) for l in block):
                removed = True
            else:
                out.extend(block)
            block = None

    for line in p.read_text(encoding="utf-8").splitlines(keepends=True):
        if line.strip() == f"[[{header}]]":
            flush()
            block = [line]
        elif block is not None and line.lstrip().startswith("["):
            flush()
            out.append(line)
        elif block is not None:
            block.append(line)
        else:
            out.append(line)
    flush()
    p.write_text("".join(out), encoding="utf-8")
    return removed


def in_window(spec: str, now: float | None = None) -> bool:
    """spec like '08:00-21:00' (local time). Wraps past midnight if start > end."""
    t = dt.datetime.fromtimestamp(now if now is not None else time.time()).time()
    a, b = spec.split("-")
    sa, sb = dt.time.fromisoformat(a.strip()), dt.time.fromisoformat(b.strip())
    return (sa <= t <= sb) if sa <= sb else (t >= sa or t <= sb)


def day_of(now: float) -> str:
    return dt.datetime.fromtimestamp(now).strftime("%Y-%m-%d")
