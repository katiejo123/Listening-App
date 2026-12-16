"""Always-on listener. Audio is held in memory only, transcribed locally, then discarded; only text is stored."""
from __future__ import annotations

import collections
import json
import logging
import queue
import re
import threading
import time

import numpy as np

from .config import data_path, in_window
from .db import connect

log = logging.getLogger("kitchen.capture")

SR = 16000
FRAME = 480  # 30 ms
HALLUCINATIONS = {"thank you", "thanks for watching", "thank you for watching", "you", "bye", "okay", "so"}


class Segmenter:
    """Energy-based speech segmenter with an adaptive noise floor (dishwasher, fan, etc.)."""

    def __init__(self, min_rms: float, hang_s: float = 0.9, max_s: float = 25.0, min_s: float = 0.6, pre_s: float = 0.3):
        self.min_rms = min_rms
        self.hang = int(hang_s * SR)
        self.max = int(max_s * SR)
        self.min = int(min_s * SR)
        self.pre = collections.deque(maxlen=max(1, int(pre_s * SR / FRAME)))
        self.noise = 0.003
        self.reset()

    def reset(self) -> None:
        self.active = False
        self.buf: list[np.ndarray] = []
        self.silence = 0

    def feed(self, frame: np.ndarray):
        rms = float(np.sqrt(np.mean(frame.astype(np.float32) ** 2)))
        speaking = rms > max(self.min_rms, self.noise * 2.5)
        if not self.active:
            if speaking:
                self.active = True
                self.buf = list(self.pre) + [frame]
                self.silence = 0
            else:
                self.noise = 0.98 * self.noise + 0.02 * rms
                self.pre.append(frame)
            return None
        self.buf.append(frame)
        self.silence = 0 if speaking else self.silence + len(frame)
        total = sum(len(f) for f in self.buf)
        if self.silence >= self.hang or total >= self.max:
            speech = total - self.silence
            audio = np.concatenate(self.buf)
            self.reset()
            self.pre.clear()
            return audio if speech >= self.min else None
        return None


def pause_file(cfg):
    return data_path(cfg, "pause.json")


def is_paused(cfg: dict) -> bool:
    p = pause_file(cfg)
    if not p.exists():
        return False
    try:
        until = json.loads(p.read_text()).get("until")
    except Exception:
        return True
    if until is None:
        return True
    if time.time() < until:
        return True
    p.unlink(missing_ok=True)
    return False


def _clean(text: str) -> str | None:
    t = re.sub(r"\s+", " ", text).strip()
    if len(t.split()) < 2:
        return None
    if re.sub(r"[^a-z ]", "", t.lower()).strip() in HALLUCINATIONS:
        return None
    return t


def run(cfg: dict) -> None:
    import sounddevice as sd
    from faster_whisper import WhisperModel

    c = cfg["capture"]
    from .tv import TvMonitor

    from .commands import Commander
    from .notify import Notifier

    commander = Commander(cfg)
    log.info("voice commands: %s", f"on, wake phrase '{cfg['commands']['wake']}'" if commander.enabled else "off")

    from . import speech

    def reply(name, message) -> None:
        threading.Thread(target=lambda: Notifier(commander.cfg).send_private(name, "Kitchen", message),
                         daemon=True).start()
        speech.say(commander.cfg, message)  # also out loud, if spoken replies are switched on

    from .state import listener_alive, log_event, read_state, write_state

    ev_con = connect(cfg)
    prev = read_state(cfg)
    if prev.get("running"):  # last run ended without saying goodbye: close its band where its heartbeat stopped
        log_event(ev_con, "capture_end", "unexpected", ts=prev.get("ts"))
    log_event(ev_con, "capture_start")
    import atexit

    def _goodbye() -> None:
        try:
            write_state(cfg, running=False, error=read_state(cfg).get("error"))  # keep a crash reason for Health
            log_event(connect(cfg), "capture_end", "stopped")
        except Exception:
            pass

    atexit.register(_goodbye)
    shared = {"guest_until": 0.0, "enrolled": [], "last_guest_event": 0.0}

    def tv_changed(on: bool, muted: bool) -> None:
        log_event(connect(cfg), "tv_on" if on else "tv_off", "muted" if muted else "")

    monitor = TvMonitor(cfg, on_change=tv_changed)
    monitor.start()  # idle until at least one source is configured; picks up `tv add` within about a minute
    log.info("TV awareness: %d source(s), mode=%s", len(monitor.sources), cfg["tv"]["mode"])
    log.info("loading whisper model %s", c["whisper_model"])
    model = WhisperModel(c["whisper_model"], device="cpu", compute_type="int8")
    work: queue.Queue = queue.Queue(maxsize=20)
    frames: queue.Queue = queue.Queue(maxsize=400)

    def transcriber() -> None:
        from .speakers import GuestTracker, SpeakerID, gate

        con = connect(cfg)
        ident = None
        if cfg["speakers"]["enabled"]:
            try:
                ident = SpeakerID(cfg, con)
                log.info("speaker ID ready; enrolled: %s", ", ".join(ident.names) or "nobody yet")
            except Exception:
                log.exception("speaker ID unavailable; continuing without it")
        tracker = GuestTracker(cfg["speakers"])
        last_name, last_ts = None, 0.0
        while True:
            audio = work.get()
            now = time.time()
            who = None
            if ident is not None:
                try:
                    ident.maybe_reload(con)
                    who = ident.identify(audio)
                except Exception:
                    log.exception("speaker ID failed on a segment")
            tv_on = monitor.enabled and monitor.audible()
            store, purge_since = gate(who, tv_on, monitor.t["mode"], tracker, now)
            if purge_since is not None:
                con.execute("DELETE FROM transcript WHERE analyzed=0 AND ts>=?", (purge_since,))
                con.commit()
                log.info("guests detected: recent text removed, staying quiet while they are around")
            shared["guest_until"] = tracker.until
            shared["enrolled"] = list(ident.names) if ident is not None else []
            if tracker.until > now and now - shared["last_guest_event"] > 30:
                shared["last_guest_event"] = now
                log_event(con, "guest", str(tracker.until), ts=now)
            enrolled = ident.names if ident is not None else []
            can_command = commander.enabled and (
                who in enrolled if commander.c["who"] == "enrolled" else who != "guest")
            if not store and not can_command:
                continue  # e.g. a guest session: only an enrolled voice may still give a command
            speaker = who if who not in (None, "uncertain") else None
            if who is None and last_name and now - last_ts < 6:
                speaker = last_name  # a very short reply usually belongs to whoever was just talking
            if speaker not in (None, "guest"):
                last_name, last_ts = speaker, now
            try:
                extra = {"initial_prompt": commander.c["wake"]} if commander.enabled and commander.c["bias_whisper"] else {}
                segs, _ = model.transcribe(
                    audio, language=c["language"] or None, vad_filter=True,
                    condition_on_previous_text=False, beam_size=1, **extra,
                )
                for s in segs:
                    if s.no_speech_prob > 0.6 or s.avg_logprob < -1.0:
                        continue
                    if commander.enabled:  # before _clean(): a one-word wake phrase must not be filtered out
                        res = commander.handle(s.text, speaker, time.time(), enrolled)
                        if res is not None:  # a command is acted on, never stored
                            if res.message:
                                log_event(con, "command", res.message)
                            if res.message and speaker:
                                reply(speaker, res.message)
                            continue
                    if not store:
                        continue
                    text = _clean(s.text)
                    if text:
                        con.execute("INSERT INTO transcript(ts,text,speaker,tv) VALUES(?,?,?,?)",
                                    (time.time(), text, speaker, int(tv_on)))
                        con.commit()
            except Exception:
                log.exception("transcription failed")

    threading.Thread(target=transcriber, daemon=True).start()

    def callback(indata, n, t, status):
        try:
            frames.put_nowait(indata[:, 0].copy())
        except queue.Full:
            pass

    seg = Segmenter(c["min_rms"])
    talking = speech.Gate(cfg)  # don't listen to our own voice
    device = c["device"] or None
    last_check, listening, last_beat, last_reason = 0.0, True, 0.0, None
    log.info("listening (device=%s)", device or "default")
    with sd.InputStream(samplerate=SR, channels=1, dtype="float32", blocksize=FRAME, device=device, callback=callback):
        while True:
            frame = frames.get()
            now = time.time()
            if now - last_check > 2:
                last_check = now
                in_hours, paused = in_window(c["active_hours"], now), is_paused(cfg)
                listening = in_hours and not paused
                reason = "on" if listening else ("paused" if paused else "hours")
                if reason != last_reason:
                    log_event(ev_con, "listen", reason, ts=now)
                    last_reason = reason
                if now - last_beat > 10:
                    last_beat = now
                    write_state(cfg, running=True, listening=listening, reason=reason, tv_on=monitor.on,
                                tv_muted=monitor.muted, guest_until=shared["guest_until"],
                                enrolled=shared["enrolled"], wake=bool(commander.enabled))
            if not listening or talking.speaking(now):
                seg.reset()
                continue
            audio = seg.feed(frame)
            if audio is not None:
                try:
                    work.put_nowait(audio)
                except queue.Full:
                    log.warning("transcriber is behind; dropped a segment (try whisper_model = base.en)")
