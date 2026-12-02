"""Spoken replies through the laptop speakers, as an option you can switch on and off.

While it speaks, and for a moment after, the microphone is ignored, so the kitchen never hears itself and answers
its own voice. Uses the voices already installed in Windows (no download, nothing leaves the computer)."""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import threading
import time

from . import config as C
from .config import in_window

log = logging.getLogger("kitchen.speech")
TAIL = 1.5  # keep ignoring the microphone this long after the last word, for echo in the room
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def marker(cfg: dict):
    return C.data_path(cfg, "speaking.json")


def clean(text: str, limit: int = 220) -> str:
    t = re.sub(r"\s+", " ", re.sub(r"[^\w\s.,!?'$%:;()/-]", " ", text or "")).strip()
    return t[:limit]


def seconds_for(text: str) -> float:
    return 1.0 + len(text.split()) * 0.45


def _powershell_say(cfg: dict, text: str, voice: str | None = None) -> None:
    sp = cfg["speech"]
    script = ("Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
              "$s.Rate = [int]$env:KITCHEN_RATE; $s.Volume = [int]$env:KITCHEN_VOLUME;"
              "if ($env:KITCHEN_VOICE) { try { $s.SelectVoice($env:KITCHEN_VOICE) } catch {} };"
              "$s.Speak($env:KITCHEN_SAY)")
    env = {**os.environ, "KITCHEN_SAY": text, "KITCHEN_VOICE": voice if voice is not None else sp["voice"],
           "KITCHEN_RATE": str(max(-10, min(10, int(sp["rate"])))), "KITCHEN_VOLUME": str(max(0, min(100, int(sp["volume"]))))}
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], env=env, timeout=60,
                   capture_output=True, creationflags=_NO_WINDOW)


def _other_say(cfg: dict, text: str, voice: str | None = None) -> None:
    for cmd in (["say", text], ["espeak", text]):  # macOS / Linux, for testing away from Windows
        try:
            subprocess.run(cmd, timeout=60, capture_output=True)
            return
        except FileNotFoundError:
            continue
    log.warning("no text-to-speech available on this system")


def _engine(cfg: dict, text: str, voice: str | None = None) -> None:
    (_powershell_say if sys.platform == "win32" else _other_say)(cfg, text, voice)


def say(cfg: dict, text: str, kind: str = "reply", now: float | None = None, force: bool = False,
        run=None, wait: bool = False) -> bool:
    """Speak this out loud if spoken replies are on. Returns True if it was spoken (or queued to be).
    force=True is for the Test button: it ignores the on/off switch and the quiet hours."""
    now = now if now is not None else time.time()
    sp = cfg["speech"]
    t = clean(text)
    if not t or (not force and (not sp["enabled"] or not in_window(sp["hours"], now))):
        return False
    if kind == "suggestion" and not force and not sp["suggestions"]:
        return False
    try:
        marker(cfg).write_text(json.dumps({"until": now + seconds_for(t) + TAIL + 2}))  # before the first word
    except OSError:
        pass

    def job() -> None:
        try:
            (run or _engine)(cfg, t)
        except Exception as e:  # a missing or broken voice must never take anything else down
            log.warning("could not speak: %s", e)
        finally:
            try:
                marker(cfg).write_text(json.dumps({"until": time.time() + TAIL}))
            except OSError:
                pass

    if wait:
        job()
    else:
        threading.Thread(target=job, daemon=True).start()
    return True


def say_suggestion(cfg: dict, kind: str, title: str, hide_from, now: float | None = None) -> bool:
    """Read a new suggestion aloud, but never one that is a surprise or hidden from someone, and not with guests about
    or while listening is paused."""
    if kind == "gift" or hide_from or not cfg["speech"]["suggestions"]:
        return False
    from .capture import is_paused
    from .state import read_state

    now = now if now is not None else time.time()
    if is_paused(cfg) or float(read_state(cfg).get("guest_until", 0) or 0) > now:
        return False
    return say(cfg, "New suggestion. " + title, "suggestion", now)


def voices() -> list[str]:
    if sys.platform != "win32":
        return []
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                              "Add-Type -AssemblyName System.Speech; (New-Object System.Speech.Synthesis.SpeechSynthesizer)"
                              ".GetInstalledVoices() | ForEach-Object { $_.VoiceInfo.Name }"],
                             capture_output=True, text=True, timeout=20, creationflags=_NO_WINDOW).stdout
        return [v.strip() for v in out.splitlines() if v.strip()]
    except Exception:
        return []


class Gate:
    """For the listener: True while the laptop is talking (and a moment after). Reads the marker at most a few times a second."""

    def __init__(self, cfg: dict):
        self.path, self.until, self.checked = marker(cfg), 0.0, 0.0

    def speaking(self, now: float) -> bool:
        if now - self.checked > 0.25:
            self.checked = now
            try:
                self.until = float(json.loads(self.path.read_text()).get("until", 0))
            except (OSError, ValueError):
                self.until = 0.0
        return now < self.until
