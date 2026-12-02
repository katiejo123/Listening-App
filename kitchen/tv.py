"""TV awareness: know when a TV is audible so its voices are never mistaken for people (or guests).

Every source answers one question: is the TV on (and is it muted)? Sources are plain config entries, so you can
combine several. The ones that talk HTTP need no extra libraries. Anything else can be reached through the
generic "command" source (for example adb for Android TV / Fire TV)."""
from __future__ import annotations

import json
import logging
import os
import re
import socket
import subprocess
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass

from . import config as C

log = logging.getLogger("kitchen.tv")

OFF_STATES = {"off", "standby", "unavailable", "unknown", "none", ""}
OFFLINE_MEANS_OFF = {"roku", "samsung", "tcp"}  # these TVs stop answering when they are off


@dataclass
class Reading:
    on: bool | None  # None = could not tell
    muted: bool | None = None
    detail: str = ""


def _fetch(url: str, headers: dict | None = None, timeout: float = 4.0) -> str:
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def _base(s: dict, default_port: int | None = None) -> str:
    port = s.get("port", default_port)
    return f"http://{s['host']}" + (f":{port}" if port else "")


def _dig(d, path: str):
    for part in path.split("."):
        d = d[int(part)] if isinstance(d, list) else d[part]
    return d


# ---------------------------------------------------------------------------------------------- sources
def check_shelly(s: dict) -> Reading:
    """Shelly smart plug with power metering (Gen1 and Gen2/Plus). On = drawing at least threshold_w."""
    gen, ch, thr = str(s.get("gen", "auto")), int(s.get("channel", 0)), float(s.get("threshold_w", 20))
    base = _base(s)
    if gen in ("2", "auto"):
        try:
            w = float(json.loads(_fetch(f"{base}/rpc/Switch.GetStatus?id={ch}"))["apower"])
            return Reading(w >= thr, detail=f"{w:.1f} W")
        except Exception:
            if gen == "2":
                raise
    w = float(json.loads(_fetch(f"{base}/status"))["meters"][ch]["power"])
    return Reading(w >= thr, detail=f"{w:.1f} W")


def check_tasmota(s: dict) -> Reading:
    """Tasmota plug with energy monitoring."""
    thr = float(s.get("threshold_w", 20))
    d = json.loads(_fetch(f"{_base(s)}/cm?cmnd=Status%208"))
    w = float(d["StatusSNS"]["ENERGY"]["Power"])
    return Reading(w >= thr, detail=f"{w:.1f} W")


def check_roku(s: dict) -> Reading:
    """Roku External Control Protocol; on by default on the local network."""
    root = ET.fromstring(_fetch(f"{_base(s, 8060)}/query/device-info"))
    mode = (root.findtext("power-mode") or "").strip()
    return Reading(mode == "PowerOn", detail=f"power-mode={mode or '?'}")


def check_samsung(s: dict) -> Reading:
    """Samsung Tizen TVs answer on port 8001 while on. Best effort: confirm with `kitchen tv test`."""
    d = json.loads(_fetch(f"{_base(s, 8001)}/api/v2/"))
    state = str(d.get("device", {}).get("PowerState", "on")).lower()
    return Reading(state == "on", detail=f"PowerState={state}")


def check_homeassistant(s: dict) -> Reading:
    """Any device Home Assistant already knows (LG, Samsung, Android TV, Apple TV, Kasa plugs, ...)."""
    token = C.get_secret("homeassistant") or os.environ.get("HASS_TOKEN")
    if not token:
        return Reading(None, detail="no token; run: python -m kitchen setsecret homeassistant")
    d = json.loads(_fetch(f"{s['url'].rstrip('/')}/api/states/{s['entity']}", {"Authorization": f"Bearer {token}"}))
    state = str(d.get("state", "")).lower()
    muted = d.get("attributes", {}).get("is_volume_muted")
    return Reading(state not in OFF_STATES, muted if isinstance(muted, bool) else None, f"state={state}")


def check_http(s: dict) -> Reading:
    """Generic JSON endpoint: read a value at `path` and compare with `above` or `on_values`."""
    d = json.loads(_fetch(s["url"], s.get("headers")))
    v = _dig(d, s["path"]) if s.get("path") else d
    if "above" in s:
        return Reading(float(v) >= float(s["above"]), detail=f"value={v}")
    if "on_values" in s:
        return Reading(str(v).lower() in [str(x).lower() for x in s["on_values"]], detail=f"value={v}")
    return Reading(bool(v), detail=f"value={v}")


def check_command(s: dict) -> Reading:
    """Run any program. On = output matches on_regex, or (without on_regex) exit code 0.
    Example for Android TV / Fire TV: cmd = ["adb","-s","192.168.1.50:5555","shell","dumpsys","power"],
    on_regex = "mWakefulness=Awake"."""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    p = subprocess.run(s["cmd"], capture_output=True, text=True, timeout=float(s.get("timeout", 8)),
                       creationflags=flags)
    if s.get("on_regex"):
        return Reading(bool(re.search(s["on_regex"], p.stdout + p.stderr)), detail=f"exit={p.returncode}")
    return Reading(p.returncode == 0, detail=f"exit={p.returncode}")


def check_tcp(s: dict) -> Reading:
    """TV is on if a port accepts connections (for TVs that close their ports in standby)."""
    socket.create_connection((s["host"], int(s["port"])), timeout=2).close()
    return Reading(True, detail=f"port {s['port']} open")


SOURCES = {
    "shelly": check_shelly, "tasmota": check_tasmota, "roku": check_roku, "samsung": check_samsung,
    "homeassistant": check_homeassistant, "http": check_http, "command": check_command, "tcp": check_tcp,
}
REQUIRED = {
    "shelly": ["host"], "tasmota": ["host"], "roku": ["host"], "samsung": ["host"], "tcp": ["host", "port"],
    "homeassistant": ["url", "entity"], "http": ["url"], "command": ["cmd"],
}


def check(s: dict) -> Reading:
    t = s.get("type")
    fn = SOURCES.get(t)
    if fn is None:
        return Reading(None, detail=f"unknown source type {t!r}")
    try:
        return fn(s)
    except OSError as e:  # includes timeouts and HTTP errors
        return Reading(False if t in OFFLINE_MEANS_OFF else None, detail=f"unreachable ({e.__class__.__name__})")
    except Exception as e:
        return Reading(None, detail=f"error: {e.__class__.__name__}: {e}")


# ---------------------------------------------------------------------------------------------- monitor
class TvMonitor:
    """Polls the sources in the background. Reading `audible` is cheap and thread-safe."""

    def __init__(self, cfg: dict, sources: list | None = None, on_change=None):
        self.on_change = on_change
        self.t = cfg["tv"]
        self.sources = list(self.t["sources"] if sources is None else sources)
        self.on = False
        self.muted = False
        self._last_known = time.time()
        self._stop = threading.Event()

    @property
    def enabled(self) -> bool:
        return bool(self.sources) and self.t["mode"] != "ignore"

    def audible(self) -> bool:
        return self.on and not self.muted

    def poll_once(self, now: float | None = None) -> list[tuple[dict, Reading]]:
        now = now if now is not None else time.time()
        results = [(s, check(s)) for s in self.sources]
        known = [r for _, r in results if r.on is not None]
        if known:
            self._last_known = now
            on = all(r.on for r in known) if self.t["combine"] == "all" else any(r.on for r in known)
            muted = any(r.muted is True for r in known)
            if on != self.on or muted != self.muted:
                log.info("TV %s%s", "on" if on else "off", " (muted)" if on and muted else "")
                if self.on_change:
                    self.on_change(on, muted)
            self.on, self.muted = on, muted
        elif now - self._last_known > self.t["stale_s"]:
            if self.on:
                log.info("TV sources unreadable for a while; assuming the TV is off")
                if self.on_change:
                    self.on_change(False, False)
            self.on = self.muted = False
        return results

    def reload(self) -> None:
        """Pick up `tv add` / `tv remove` without restarting the listener."""
        fresh = C.load()["tv"]
        self.t, self.sources = fresh, list(fresh["sources"])

    def start(self) -> None:
        def loop() -> None:
            n = 0
            while not self._stop.is_set():
                try:
                    if n % 6 == 0:
                        self.reload()
                    n += 1
                    if self.sources:
                        self.poll_once()
                    elif self.on:
                        self.on = self.muted = False
                except Exception:
                    log.exception("TV poll failed")
                self._stop.wait(self.t["poll_s"])

        threading.Thread(target=loop, daemon=True, name="tv-monitor").start()


# ---------------------------------------------------------------------------------------------- config editing
def validate_source(src: dict) -> None:
    t = src.get("type")
    if t not in SOURCES:
        raise ValueError(f"type must be one of: {', '.join(sorted(SOURCES))}")
    missing = [k for k in REQUIRED[t] if not src.get(k)]
    if missing:
        raise ValueError(f"a '{t}' source needs: {', '.join(missing)}")


def add_source(src: dict) -> str:
    """Append a [[tv.sources]] block to config.local.toml. Returns the (unique) name."""
    validate_source(src)
    taken = {s.get("name") for s in C.load()["tv"]["sources"]}
    base = re.sub(r"[^A-Za-z0-9_.:-]", "-", src.get("name") or f"{src['type']}-{src.get('host') or src.get('entity') or 'tv'}")
    name, i = base, 2
    while name in taken:
        name, i = f"{base}-{i}", i + 1
    C.append_block("tv.sources", {"name": name, **{k: v for k, v in src.items() if k != "name"}})
    return name


def remove_source(name: str) -> bool:
    return C.remove_block("tv.sources", name)
