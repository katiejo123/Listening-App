"""Small shared state between the listener process and the dashboard: a heartbeat file and an event log.
Events hold no conversation text: only what the system did (listening on/off, TV on/off, guests, commands)."""
from __future__ import annotations

import json
import os
import time

from .config import data_path


def log_event(con, kind: str, detail: str = "", ts: float | None = None) -> None:
    con.execute("INSERT INTO events(ts,kind,detail) VALUES(?,?,?)", (ts if ts is not None else time.time(), kind, detail))
    con.commit()


def write_state(cfg: dict, **fields) -> None:
    path = data_path(cfg, "state.json")
    tmp = str(path) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"ts": time.time(), "pid": os.getpid(), **fields}, f)
    os.replace(tmp, path)


def read_state(cfg: dict) -> dict:
    try:
        with open(data_path(cfg, "state.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def listener_alive(state: dict, now: float | None = None, stale_s: float = 40.0) -> bool:
    return bool(state.get("running")) and (now if now is not None else time.time()) - state.get("ts", 0) < stale_s
