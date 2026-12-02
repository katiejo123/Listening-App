"""Voice commands. A wake phrase of your choosing, enrolled voices only, plain-language "turn on/off the X".

Order of checks, so ambient chatter never triggers anything:
  1. The clip must already have passed the TV/guest gate (TV and guest voices never reach this code).
  2. The text must start with the wake phrase (fuzzy match, because speech-to-text mishears unusual words).
  3. The speaker must be an enrolled household voice (unless `who = "anyone"`).
  4. The device must be on the allowlist, and is checked against a hard block list again at switch time."""
from __future__ import annotations

import collections
import difflib
import logging
import re
import time
from dataclasses import dataclass

from . import config as C
from . import control

log = logging.getLogger("kitchen.commands")

STOPWORDS = {"hey", "ok", "okay", "hi", "hello", "please", "yes", "no", "the", "a", "tv", "turn", "on", "off"}


def normalize(text: str) -> str:
    t = text.lower()
    t = re.sub(r"\bt\.?\s?v\b", "tv", t)  # "T.V." / "t v" -> "tv"
    t = re.sub(r"[^a-z0-9' ]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def validate_wake(phrase: str) -> str:
    n = normalize(phrase)
    words = n.split()
    if not words or len(words) > 4:
        raise ValueError("Use one to four words.")
    if len(n.replace(" ", "")) < 5:
        raise ValueError("That is too short; short phrases trigger by accident. Use at least 5 letters.")
    if all(w in STOPWORDS for w in words):
        raise ValueError("That phrase is too common in everyday speech. Pick something more distinctive.")
    return n


def match_wake(ntext: str, phrases: list[str], threshold: float = 0.8) -> str | None:
    """If the text starts with (or is within two words of the start of) a wake phrase, return what follows it
    (empty string if nothing follows). Otherwise None."""
    words = ntext.split()
    best = None  # (ratio, end_index)
    for ph in phrases:
        pw = normalize(ph).split()
        if not pw:
            continue
        target = " ".join(pw)
        for offset in range(0, 3):
            for n in (len(pw), len(pw) + 1, len(pw) - 1):
                if n < 1 or offset + n > len(words):
                    continue
                r = difflib.SequenceMatcher(None, " ".join(words[offset : offset + n]), target).ratio()
                if r >= threshold and (best is None or r > best[0]):
                    best = (r, offset + n)
    return None if best is None else " ".join(words[best[1] :])


_ART = r"(?:the |my |our )?"
_PATTERNS = [
    re.compile(rf"^(?:please )?(?:turn|switch|put) (?P<state>on|off) {_ART}(?P<dev>.+?)(?: please)?$"),
    re.compile(rf"^(?:please )?(?:turn|switch|put) {_ART}(?P<dev>.+?) (?P<state>on|off)(?: please)?$"),
    re.compile(rf"^{_ART}(?P<dev>.+?) (?P<state>on|off)(?: please)?$"),
]


_NUM = r"(?P<n>\d+(?:\.\d+)?)"
_ACTION_PATTERNS = [
    (re.compile(rf"^(?:please )?(?P<v>lock|unlock|open|close|arm|disarm) {_ART}(?P<dev>.+?)(?: please)?$"), None),
    (re.compile(rf"^(?:please )?set {_ART}(?P<dev>.+?) to {_NUM}(?: degrees| percent)?(?: please)?$"), "set"),
    (re.compile(rf"^(?:please )?(?P<v>raise|lower|turn up|turn down) {_ART}(?P<dev>.+?)(?: by {_NUM}(?: degrees| percent)?)?(?: please)?$"), None),
    (re.compile(r"^(?:please )?make it (?P<v>warmer|cooler|colder)(?: in here)?(?: please)?$"), None),
]
_VERB = {"raise": "up", "turn up": "up", "warmer": "up", "lower": "down", "turn down": "down", "cooler": "down", "colder": "down"}


def parse_action(ntext: str):
    """'unlock the front door' -> ('unlock', 'front door', None); 'set the thermostat to 70' -> ('set', 'thermostat', 70.0);
    'turn on the tv' -> ('on', 'tv', None). 'make it warmer' has no device name, so the one thermostat is used."""
    t = ntext.strip()
    for pat, fixed in _ACTION_PATTERNS:
        m = pat.match(t)
        if not m:
            continue
        g = m.groupdict()
        n = float(g["n"]) if g.get("n") else None
        if fixed:
            return fixed, g["dev"].strip(), n
        v = g["v"]
        return _VERB.get(v, v), (g.get("dev") or "").strip() or "@thermostat", n
    on = parse_intent(t)
    return None if on is None else ("on" if on[0] else "off", on[1], None)


def parse_intent(ntext: str):
    """'turn on the tv' -> (True, 'tv'). Returns None if it is not an on/off request."""
    for p in _PATTERNS:
        m = p.match(ntext.strip())
        if m:
            return m.group("state") == "on", m.group("dev").strip()
    return None


def build_devices(cfg: dict) -> list[dict]:
    devs = []
    for d in cfg["commands"]["devices"]:
        devs.append({"name": d["name"], "aliases": d.get("aliases", []), "sources": [d]})
    if not any(normalize(d["name"]) == "tv" for d in devs):
        ctrl = [s for s in cfg["tv"]["sources"] if s.get("control", True) is not False and s.get("type") in control.CAPABLE]
        ctrl.sort(key=lambda s: control.PRIORITY.get(s["type"], 9))
        if ctrl:
            devs.append({"name": "tv", "aliases": ["television"], "sources": ctrl})
    return devs


def find_device(spoken: str, devices: list[dict]):
    spoken = normalize(spoken)
    names = {}
    for d in devices:
        for n in [d["name"], *d.get("aliases", [])]:
            names[normalize(n)] = d
    if spoken in names:
        return names[spoken]
    close = difflib.get_close_matches(spoken, list(names), n=1, cutoff=0.8)
    return names[close[0]] if close else None


def _device_for(cfg: dict, spoken: str):
    devs = build_devices(cfg)
    if spoken == "@thermostat":  # "make it warmer": the only thermostat, if there is exactly one
        found = [d for d in devs if any(str(s.get("entity", "")).startswith("climate.") for s in d["sources"])]
        return found[0] if len(found) == 1 else None
    return find_device(spoken, devs)


_DONE = {"on": "turned on", "off": "turned off", "lock": "locked", "unlock": "unlocked", "open": "opened", "close": "closed",
         "arm": "armed", "disarm": "disarmed"}


def run_action(cfg: dict, action: str, spoken: str, value: float | None = None, approved: bool = False) -> str:
    """Do it now. Returns a short human-readable result; never raises."""
    dev = _device_for(cfg, spoken)
    if dev is None:
        known = ", ".join(d["name"] for d in build_devices(cfg)) or "none set up yet"
        what = "a thermostat to adjust" if spoken == "@thermostat" else f"a device called '{spoken}'"
        return f"I don't know {what}. Known: {known}."
    errors = []
    for src in dev["sources"]:
        try:
            word = control.set_action(src, action, dev["name"], approved, value, cfg["commands"])
            return f"Done: {dev['name']} {_DONE.get(word, word)}."
        except control.ControlError as e:
            errors.append(str(e))
    return f"Couldn't {action} the {dev['name']}: {errors[-1]}"


def needs_approval(cfg: dict, action: str, spoken: str):
    """The device, if this request has to be approved with a PIN first."""
    dev = _device_for(cfg, spoken)
    if dev and any(control.needs_pin(dev["name"], s, action) for s in dev["sources"]):
        return dev
    return None


def run_intent(cfg: dict, on: bool, spoken: str) -> str:
    """Do it. Returns a short human-readable result; never raises."""
    dev = find_device(spoken, build_devices(cfg))
    if dev is None:
        known = ", ".join(d["name"] for d in build_devices(cfg)) or "none set up yet"
        return f"I don't know a device called '{spoken}'. Known: {known}."
    errors = []
    for src in dev["sources"]:
        try:
            control.set_power(src, on, dev["name"])
            return f"Done: {dev['name']} turned {'on' if on else 'off'}."
        except control.ControlError as e:
            errors.append(str(e))
    return f"Couldn't turn {'on' if on else 'off'} the {dev['name']}: {errors[-1]}"


# ------------------------------------------------------------------------------------------ talking to the kitchen itself
_RATE = [
    (re.compile(r"^(?:no )?(?:that'?s|that is|that was|thats) (?:wrong|not right|not true|a bad suggestion)$|^never suggest that again$|^don'?t suggest that again$"), "wrong"),
    (re.compile(r"^(?:dismiss|skip|ignore) (?:that|it)$|^not interested$|^no thanks$"), "dismiss"),
    (re.compile(r"^(?:yes )?(?:add|accept) (?:that|it)(?: one)?$|^yes add it$"), "accept"),
]
_PAUSE = [
    re.compile(r"^we have (?:company|guests|visitors|people over)(?: for (?P<n>\d+) (?P<u>hours?|minutes?))?$"),
    re.compile(r"^guest mode(?: for (?P<n>\d+) (?P<u>hours?|minutes?))?$"),
    re.compile(r"^(?:stop|pause) listening(?: for (?P<n>\d+) (?P<u>hours?|minutes?))?$"),
]


def handle_meta(cfg: dict, body: str, now: float) -> str | None:
    """'that's wrong' or 'we have company'. Returns what to say back, or None if this isn't one of those."""
    b = body.strip()
    for pat, act in _RATE:
        if pat.match(b):
            return _rate_last(cfg, act, now)
    for pat in _PAUSE:
        m = pat.match(b)
        if m:
            n, u = m.group("n"), m.group("u")
            secs = (int(n) * (3600 if u.startswith("hour") else 60)) if n else 3 * 3600
            secs = min(secs, 12 * 3600)
            import json as _json

            from .capture import pause_file

            pause_file(cfg).write_text(_json.dumps({"until": now + secs}))
            hrs = secs / 3600
            return f"Okay, I'll stay quiet for {hrs:g} {'hour' if hrs == 1 else 'hours'}." if secs >= 3600 else f"Okay, I'll stay quiet for {secs // 60} minutes."
    return None


def _rate_last(cfg: dict, action: str, now: float) -> str:
    from . import feedback
    from .db import connect

    con = connect(cfg)
    try:
        r = con.execute("SELECT id,title FROM suggestions WHERE status='sent' AND created>=? ORDER BY created DESC LIMIT 1",
                        (now - 6 * 3600,)).fetchone()
        if r is None:
            return "I haven't suggested anything lately that I could mark."
        feedback.apply(con, cfg, r["id"], action, now)
        return {"wrong": "Got it, marked wrong and I'll learn from it: ", "dismiss": "Dismissed: ", "accept": "Added: "}[action] + r["title"]
    finally:
        con.close()


@dataclass
class Result:
    consumed: bool  # True = this text was a command (or the wake phrase): do not store it
    message: str | None = None  # confirmation to send to the speaker's phone, if any


class Commander:
    def __init__(self, cfg: dict):
        self.cfg, self.c = cfg, cfg["commands"]
        self.armed_until = 0.0
        self.recent: collections.deque[float] = collections.deque()
        self._loaded = time.time()

    @property
    def enabled(self) -> bool:
        return bool(self.c["enabled"] and self.c["wake"])

    def maybe_reload(self, now: float, every: float = 60.0) -> None:
        """Pick up `wake set`, `device add` etc. without restarting the listener."""
        if now - self._loaded > every:
            self.cfg = C.load()
            self.c = self.cfg["commands"]
            self._loaded = now

    def phrases(self) -> list[str]:
        return [self.c["wake"], *self.c["wake_aliases"]]

    def handle(self, text: str, speaker: str | None, now: float, enrolled: list[str]) -> Result | None:
        self.maybe_reload(now)
        if not self.enabled:
            return None
        ntext = normalize(text)
        if now < self.armed_until:
            self.armed_until = 0.0
            body = match_wake(ntext, self.phrases(), self.c["match_threshold"])
            body = ntext if body is None else body  # they may repeat the wake phrase anyway
        else:
            body = match_wake(ntext, self.phrases(), self.c["match_threshold"])
            if body is None:
                return None
            if not body:  # wake phrase on its own: the next clip is the command
                self.armed_until = now + self.c["arm_seconds"]
                return Result(True, None)
        # from here on the text is a command attempt and is never stored
        if self.c["who"] == "enrolled" and speaker not in enrolled:
            log.info("ignored a command: speaker not verified as an enrolled voice")
            return Result(True, None)
        while self.recent and now - self.recent[0] > 60:
            self.recent.popleft()
        if len(self.recent) >= self.c["max_per_minute"]:
            log.warning("command rate limit reached; ignoring")
            return Result(True, None)
        self.recent.append(now)
        said = handle_meta(self.cfg, body, now)
        if said is not None:
            return Result(True, said)
        intent = parse_action(body)
        if intent is None:
            return Result(True, "I heard the wake phrase but didn't understand. Try: 'turn on the TV'.")
        action, spoken, value = intent
        dev = needs_approval(self.cfg, action, spoken)
        if dev is not None:  # locks, doors, alarms...: never done on a voice alone
            from . import approvals

            msg = approvals.request(self.cfg, dev["name"], action, spoken, value, speaker, now)
            log.info("command by %s needs approval: %s %s -> %s", speaker, action, dev["name"], msg)
            return Result(True, msg)  # always tell them, whatever `confirm` says
        msg = run_action(self.cfg, action, spoken, value)
        log.info("command by %s: %s -> %s", speaker, action, msg)
        return Result(True, msg if self.c["confirm"] else None)


def add_device(src: dict) -> str:
    """Validate and save a controllable device. Raises ValueError with a plain-language reason."""
    from . import tv

    t = src.get("type")
    if t not in control.CAPABLE:
        raise ValueError(f"can't control '{t}' devices. Use one of: {', '.join(sorted(control.CAPABLE))}")
    if not src.get("name"):
        raise ValueError("give the device a name, such as 'kitchen lights'")
    pre = "cmd_" if t == "command" else "url_"
    acts = [k for k in src if k.startswith(("cmd_", "url_")) and k[4:] in control.ACTIONS]
    check = {k: v for k, v in src.items() if k not in ("aliases", "name", "protected", *acts)}
    if t in ("command", "http"):
        if not acts:
            raise ValueError(f"a '{t}' device needs at least one of {pre}on, {pre}off, {pre}unlock, {pre}lock ...")
    elif t in tv.REQUIRED:
        tv.validate_source(check)
    dom = src.get("entity", "").split(".")[0]
    if control.is_sensitive(src["name"], src):
        if not src.get("protected"):
            raise ValueError("locks, doors, garage, alarms, cameras and heating appliances must be added as protected "
                             "devices. They then need your PIN on your phone to unlock, open, disarm or switch on.")
    elif src.get("protected"):
        src = {k: v for k, v in src.items() if k != "protected"}  # nothing to protect
    if t == "homeassistant" and dom not in control.HA_DOMAINS | (control.PROTECTED_DOMAINS if src.get("protected") else set()):
        raise ValueError(f"Home Assistant domain must be one of: {', '.join(sorted(control.HA_DOMAINS | control.PROTECTED_DOMAINS))}")
    if any(normalize(d["name"]) == normalize(src["name"]) for d in C.load()["commands"]["devices"]):
        raise ValueError(f"there is already a device called '{src['name']}'")
    C.append_block("commands.devices", src)
    return src["name"]
