"""Household reactions (Add it / Skip / Misheard) come back through a private ntfy topic and feed both the
lists and the training data."""
from __future__ import annotations

import datetime as dt
import json
import logging
import re
import time
import urllib.request

from .config import data_path
from .db import kv_get, kv_set

log = logging.getLogger("kitchen.feedback")

LIST_FILES = {
    "grocery": "grocery.md",
    "gift": "gifts.md",
    "event": "events.md",
    "reminder": "reminders.md",
    "appointment": "reminders.md",
    "habit": "habits.md",
}


def sync(con, cfg: dict) -> int:
    n = cfg["ntfy"]
    if not n["feedback_topic"]:
        return 0
    since = kv_get(con, "ntfy_since") or "12h"
    url = f"{n['server'].rstrip('/')}/{n['feedback_topic']}/json?poll=1&since={since}"
    try:
        with urllib.request.urlopen(url, timeout=20) as r:
            lines = r.read().decode("utf-8").splitlines()
    except Exception as e:
        log.error("feedback poll failed: %s", e)
        return 0
    count = 0
    for line in lines:
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("event") != "message":
            continue
        kv_set(con, "ntfy_since", ev["id"])
        m = re.fullmatch(r"(accept|dismiss|wrong):(\d+)", (ev.get("message") or "").strip())
        if m and apply(con, cfg, int(m.group(2)), m.group(1)):
            count += 1
    return count


def apply(con, cfg: dict, sid: int, action: str, now: float | None = None) -> bool:
    now = now if now is not None else time.time()
    s = con.execute("SELECT * FROM suggestions WHERE id=?", (sid,)).fetchone()
    if not s or s["status"] != "sent":
        return False
    status = {"accept": "accepted", "dismiss": "dismissed", "wrong": "wrong"}[action]
    con.execute("UPDATE suggestions SET status=? WHERE id=?", (status, sid))
    tids = [int(x) for x in s["train_ids"].split(",") if x]
    for tid in tids:
        if action == "accept":
            con.execute("UPDATE training SET label=1, weight=2.0 WHERE id=?", (tid,))
        elif action == "wrong":
            con.execute("UPDATE training SET label=0, weight=2.0 WHERE id=?", (tid,))
    if action == "accept":
        _add_to_list(cfg, s, now, con)
        if s["kind"] in ("reminder", "appointment") and s["due"]:
            due = dt.datetime.fromisoformat(s["due"]).timestamp()
            con.execute(
                "INSERT INTO reminders(due,text,suggestion_id) VALUES(?,?,?)",
                (due, s["title"] + (" - " + s["body"] if s["body"] else ""), sid),
            )
    con.commit()
    if s["source"] == "fridge":
        from . import fridge

        fridge.after_feedback(con, s, action)
    if action == "accept":
        from . import google

        google.on_accept(cfg, con, s)  # calendar + shared lists; does nothing unless Google is connected
    return True


def _add_to_list(cfg: dict, s, now: float, con=None) -> None:
    from . import lists as L
    from . import recipes

    try:
        meta = json.loads(s["meta"] or "{}")
    except (ValueError, KeyError, IndexError):
        meta = {}
    if s["kind"] == "grocery" and meta.get("recipe"):
        recipes.save_suggested(cfg, meta["recipe"])
        recipes.apply(cfg, con, meta["recipe"], now=now)
        return
    name = LIST_FILES.get(s["kind"], "other.md")[:-3]
    if name in L.NAMES:
        text = (meta.get("item") or s["title"]).strip()
        L.add_or_restock(cfg, name, text[:1].upper() + text[1:], meta.get("store", ""), con=con, now=now)
        return
    d = data_path(cfg, "lists")
    d.mkdir(exist_ok=True)
    day = dt.datetime.fromtimestamp(now).strftime("%Y-%m-%d")
    with open(d / "other.md", "a", encoding="utf-8") as f:
        f.write(f"- [ ] {s['title']} ({day})\n")


def send_due_reminders(con, cfg: dict, notifier, now: float | None = None) -> int:
    now = now if now is not None else time.time()
    sent = 0
    for r in con.execute("SELECT id,due,text FROM reminders WHERE sent=0 AND due<=? ORDER BY due", (now,)).fetchall():
        if r["due"] >= now - 2 * 86400:  # skip ones that went stale while the laptop was off for days
            notifier.send_text("Reminder", r["text"])
            sent += 1
        con.execute("UPDATE reminders SET sent=1 WHERE id=?", (r["id"],))
    con.commit()
    return sent
