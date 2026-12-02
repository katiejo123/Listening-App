"""Notifications to phones via ntfy (Android app). Accept / dismiss buttons post back to a private topic that the
laptop polls, so nothing on the laptop is exposed to the internet.

Each household member can have their own private topic. That lets a surprise gift idea reach everyone except the
person it is for."""
from __future__ import annotations

import datetime as dt
import json
import logging
import urllib.request

from .config import data_path

log = logging.getLogger("kitchen.notify")

TAGS = {
    "grocery": "shopping_cart",
    "gift": "gift",
    "event": "tickets",
    "reminder": "bell",
    "appointment": "calendar",
    "habit": "bulb",
}


class Notifier:
    def __init__(self, cfg: dict):
        self.cfg = cfg

    def _record(self, title: str, body: str) -> None:
        with open(data_path(self.cfg, "notifications.log"), "a", encoding="utf-8") as f:
            f.write(f"{dt.datetime.now().isoformat(timespec='seconds')}\t{title}\t{body}\n")

    def _con(self):
        from .db import connect

        return connect(self.cfg)

    def _recipients(self, con, hide_from=()) -> list[str] | None:
        """Who to tell. [""] is the one shared recipient. None means 'cannot honour hide_from' (nobody to route around)."""
        from . import phone

        names = {n for n in self.cfg.get("people", {})} | {n for n in phone.people_with_app(con) if n}
        hide = {h.lower() for h in hide_from}
        if names:
            return sorted(n for n in names if n.lower() not in hide)
        return None if hide else [""]

    def targets(self, hide_from=()) -> list[str] | None:
        """Kept for callers that only care whether a hidden message can be routed at all."""
        con = self._con()
        try:
            r = self._recipients(con, hide_from)
        finally:
            con.close()
        return r

    def _canon(self, con, name: str | None) -> str:
        """The person's name as configured (case-insensitive), or '' for 'nobody in particular'."""
        from . import phone

        n = (name or "").lower()
        for known in {*self.cfg.get("people", {}), *phone.people_with_app(con)}:
            if known and known.lower() == n:
                return known
        return ""

    def _route(self, con, person: str, ntfy: dict | None, app: dict | None) -> bool:
        """Deliver to one recipient by the app and/or ntfy, per phone.delivery."""
        from . import phone

        mode = self.cfg["phone"]["delivery"]
        ok = False
        used_app = False
        if app is not None and mode in ("auto", "both", "app") and phone.has_app(con, person):
            phone.enqueue(con, person, **app)
            used_app = ok = True
        if ntfy is not None and (mode in ("ntfy", "both") or (mode == "auto" and not used_app)):
            topic = self.cfg.get("people", {}).get(person) or (self.cfg["ntfy"]["topic"] if not person else "")
            if topic:
                ok = self._post(topic, ntfy) or ok
            elif not used_app:
                log.warning("no ntfy topic or paired phone for %s; notification only written to notifications.log", person or "the household")
        return ok

    def _post(self, topic: str, payload: dict) -> bool:
        req = urllib.request.Request(
            self.cfg["ntfy"]["server"].rstrip("/"),
            data=json.dumps({**payload, "topic": topic}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            urllib.request.urlopen(req, timeout=20).read()
            return True
        except Exception as e:  # network down etc.; the log file still has the text
            log.error("ntfy post failed: %s", e)
            return False

    def _deliver(self, ntfy: dict, app: dict, hide_from=()) -> bool | None:
        con = self._con()
        try:
            recips = self._recipients(con, hide_from)
            if recips is None:
                return None
            if not recips:
                return False
            return any([self._route(con, r, ntfy, app) for r in recips])
        finally:
            con.close()

    def send_suggestion(self, sid: int, kind: str, title: str, body: str, hide_from=()) -> bool | None:
        """True/False = delivered or not. None = deliberately not sent (a surprise cannot be kept private
        without per-person topics or phones), so the caller should hold it."""
        con = self._con()
        try:
            if self._recipients(con, hide_from) is None:
                log.warning("suggestion %s must be hidden from %s but there are no per-person topics; run "
                            "`kitchen enroll NAME` for each person", sid, ",".join(hide_from))
                return None
        finally:
            con.close()
        self._record(title, body)
        n = self.cfg["ntfy"]
        fb = n["server"].rstrip("/") + "/" + n["feedback_topic"]

        def act(label: str, word: str) -> dict:
            return {"action": "http", "label": label, "url": fb, "method": "POST", "body": f"{word}:{sid}", "clear": True}

        ntfy = {"title": title, "message": body, "tags": [TAGS.get(kind, "speech_balloon")], "priority": 3,
                "actions": [act("Add it", "accept"), act("Skip", "dismiss"), act("Misheard", "wrong")]}
        app = {"kind": "suggestion", "title": title, "body": body, "ref": str(sid), "priority": 3,
               "actions": [{"id": "accept", "label": "Add it"}, {"id": "dismiss", "label": "Skip"}, {"id": "wrong", "label": "Misheard"}]}
        return self._deliver(ntfy, app, hide_from)

    def send_text(self, title: str, body: str, kind: str = "reminder") -> bool | None:
        self._record(title, body)
        return self._deliver({"title": title, "message": body, "tags": [TAGS.get(kind, "bell")], "priority": 4},
                             {"kind": "text", "title": title, "body": body, "priority": 4})

    def send_private(self, name: str | None, title: str, body: str) -> bool:
        """Reply to one person (their own phone or topic if they have one, else the shared one)."""
        self._record(title, body)
        con = self._con()
        try:
            return self._route(con, self._canon(con, name), {"title": title, "message": body, "tags": ["speech_balloon"], "priority": 3},
                               {"kind": "text", "title": title, "body": body, "priority": 3})
        finally:
            con.close()

    def send_approval(self, name: str | None, title: str, body: str, url: str = "", rid: str | None = None) -> bool:
        """A high-priority message to one person. In the app they enter the PIN right there; on ntfy a tap opens the
        PIN page. Either way the request works once and expires in two minutes."""
        self._record(title, body)
        con = self._con()
        try:
            person = self._canon(con, name)
            ntfy = {"title": title, "message": body, "tags": ["lock"], "priority": 5, "click": url,
                    "actions": [{"action": "view", "label": "Enter PIN", "url": url}]} if url else None
            app = {"kind": "approval", "title": title, "body": body, "ref": rid or "", "priority": 5, "ttl": 130,
                   "actions": [{"id": "approve", "label": "Enter PIN"}, {"id": "deny", "label": "It wasn't me"}]} if rid else None
            return self._route(con, person, ntfy, app)
        finally:
            con.close()
