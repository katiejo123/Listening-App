"""Watchdog, run every 5 minutes by the "Kitchen Watchdog" scheduled task.

- If the listener should be running (inside listening hours, not paused, not away) but has gone quiet, it restarts it.
- If the dashboard isn't answering, it starts it again.
- If listening is still down 10 minutes later, it sends one "Kitchen stopped listening" message to the phones,
  then at most one reminder every 6 hours, and one "listening again" message once it recovers.
- It saves a quick health check each run, which the dashboard shows.

These alerts are about Kitchen itself, so they don't count toward the 3-a-day suggestion limit."""
from __future__ import annotations

import json
import logging
import time

from . import health
from .config import data_path

log = logging.getLogger("kitchen.watchdog")

ALERT_AFTER_S = 10 * 60
REALERT_S = 6 * 3600
MAX_RESTARTS_PER_HOUR = 4


def _load(cfg: dict) -> dict:
    try:
        return json.loads(data_path(cfg, "watchdog.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(cfg: dict, s: dict) -> None:
    data_path(cfg, "watchdog.json").write_text(json.dumps(s), encoding="utf-8")


def _start_task(name: str) -> bool:
    """Windows: (re)start one of Kitchen's scheduled tasks."""
    import subprocess

    ps = f"Stop-ScheduledTask -TaskName '{name}' -ErrorAction SilentlyContinue; Start-ScheduledTask -TaskName '{name}'"
    try:
        p = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=60,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return p.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def tick(cfg: dict, con, notifier=None, now: float | None = None, start_task=_start_task) -> dict:
    now = now if now is not None else time.time()
    s = _load(cfg)
    rep = health.run(cfg, con, deep=False, now=now)
    by = {r["id"]: r for r in rep["results"]}
    listener, dash = by.get("listener", {}), by.get("dashboard", {})
    actions: list[str] = []
    should, _ = health._should_listen(cfg, con, now)
    down = listener.get("status") == health.FAIL and should

    s["restarts"] = [t for t in s.get("restarts", []) if now - t < 3600]
    if down:
        s.setdefault("down_since", now)
        if len(s["restarts"]) < MAX_RESTARTS_PER_HOUR:  # don't hammer a microphone that is really gone
            ok = start_task("Kitchen Capture")
            s["restarts"].append(now)
            actions.append("restarted the listener" if ok else "tried to restart the listener")
            log.warning("listener was down; restart %s", "requested" if ok else "failed")
        if now - s["down_since"] >= ALERT_AFTER_S and now - s.get("alerted", 0) >= REALERT_S:
            why = listener.get("detail", "")
            _send(cfg, notifier, "Kitchen stopped listening",
                  f"{why} It has been off for {round((now - s['down_since']) / 60)} minutes and restarting didn't fix it. "
                  "Open the dashboard's Health page on the laptop to see what to do.")
            s["alerted"] = now
            actions.append("sent a 'stopped listening' alert")
    else:
        if s.get("alerted"):
            _send(cfg, notifier, "Kitchen is listening again", "Whatever stopped it has cleared up.")
            actions.append("sent a 'listening again' message")
        s.pop("down_since", None)
        s.pop("alerted", None)

    if dash.get("status") == health.FAIL:
        start_task("Kitchen Dashboard")
        actions.append("started the dashboard")

    s["last"] = now
    _save(cfg, s)
    return {"overall": rep["overall"], "actions": actions}


def _send(cfg: dict, notifier, title: str, body: str) -> None:
    if notifier is None:
        from .notify import Notifier

        notifier = Notifier(cfg)
    try:
        notifier.send_text(title, body, kind="reminder")
    except Exception:
        log.exception("couldn't send the watchdog alert")
