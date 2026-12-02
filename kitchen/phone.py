"""The Kitchen phone app's side of the conversation.

Messages for a phone are written to a small queue (the outbox) on this computer. The app keeps one connection open to
this computer and is handed new messages the moment they exist. When the app answers (Add it, Skip, a PIN) it posts to
this computer. Nothing goes through any third-party service. To reach the laptop from outside the house the phone
uses a private network such as Tailscale, which also encrypts the traffic.

A phone pairs once with a short code shown on the dashboard. After that it holds a long random token, and only a hash
of it is kept here, so a copy of the database can't be used to impersonate the phone."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import time

from . import approvals, feedback
from . import config as C
from .db import kv_get, kv_set

log = logging.getLogger("kitchen.phone")
CODE_TTL = 600
ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O/1/I/L to misread


def _h(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


# ------------------------------------------------------------------------------------------ pairing
def new_code(con, person: str = "", now: float | None = None) -> dict:
    """A one-time code, good for 10 minutes, that links one phone to one person."""
    now = now if now is not None else time.time()
    code = "".join(secrets.choice(ALPHABET) for _ in range(8))
    kv_set(con, "phone_pair", json.dumps({"hash": _h(code), "person": person, "expires": now + CODE_TTL}))
    return {"code": code[:4] + "-" + code[4:], "expires": now + CODE_TTL}


def pair(cfg: dict, con, code: str, device_name: str, now: float | None = None) -> dict:
    now = now if now is not None else time.time()
    wait = float(kv_get(con, "phone_pair_locked", "0") or 0) - now
    if wait > 0:
        raise PermissionError("Too many wrong codes. Try again in a few minutes.")
    raw = kv_get(con, "phone_pair")
    pending = json.loads(raw) if raw else None
    code = "".join(c for c in (code or "").upper() if c in ALPHABET)
    if not pending or pending["expires"] < now or not hmac.compare_digest(pending["hash"], _h(code)):
        fails = int(kv_get(con, "phone_pair_fails", "0") or 0) + 1
        kv_set(con, "phone_pair_fails", str(fails))
        if fails >= 5:
            kv_set(con, "phone_pair_fails", "0")
            kv_set(con, "phone_pair_locked", str(now + 900))
            kv_set(con, "phone_pair", "")
        raise PermissionError("That code isn't right, or it has expired. Make a new one on the dashboard.")
    kv_set(con, "phone_pair", "")  # one use
    kv_set(con, "phone_pair_fails", "0")
    token = secrets.token_urlsafe(32)
    did = secrets.token_hex(6)
    con.execute("INSERT INTO devices(id,name,person,token_hash,created,last_seen) VALUES(?,?,?,?,?,?)",
                (did, (device_name or "Phone")[:40], pending["person"], _h(token), now, now))
    con.commit()
    last = con.execute("SELECT COALESCE(MAX(id),0) m FROM outbox").fetchone()["m"]
    return {"token": token, "device": did, "person": pending["person"], "since": last,
            "household": cfg.get("ui", {}).get("household", "")}


def auth(con, token: str, now: float | None = None):
    now = now if now is not None else time.time()
    if not token:
        return None
    d = con.execute("SELECT * FROM devices WHERE token_hash=?", (_h(token),)).fetchone()
    if d is not None and now - d["last_seen"] > 30:
        con.execute("UPDATE devices SET last_seen=? WHERE id=?", (now, d["id"]))
        con.commit()
    return d


def devices(con) -> list[dict]:
    return [dict(id=r["id"], name=r["name"], person=r["person"], created=r["created"], last_seen=r["last_seen"])
            for r in con.execute("SELECT * FROM devices ORDER BY created")]


def remove_device(con, did: str) -> bool:
    n = con.execute("DELETE FROM devices WHERE id=?", (did,)).rowcount
    con.commit()
    return bool(n)


def people_with_app(con) -> set[str]:
    return {r["person"] for r in con.execute("SELECT DISTINCT person FROM devices")}


def has_app(con, person: str) -> bool:
    """Does this person have a paired phone? (A phone paired to nobody in particular counts for everyone.)"""
    have = people_with_app(con)
    return person in have or ("" in have)


# ------------------------------------------------------------------------------------------ messages
def enqueue(con, person: str, kind: str, title: str, body: str = "", ref: str = "", actions=None, priority: int = 3,
            ttl: float | None = None, now: float | None = None) -> int:
    now = now if now is not None else time.time()
    cur = con.execute("INSERT INTO outbox(ts,person,kind,title,body,ref,actions,priority,expires) VALUES(?,?,?,?,?,?,?,?,?)",
                      (now, person or "", kind, title, body, ref, json.dumps(actions or []), priority, now + ttl if ttl else None))
    con.commit()
    return cur.lastrowid


def fetch(con, device, since: int, limit: int = 50, now: float | None = None) -> list[dict]:
    """Messages this phone hasn't seen. A message for 'nobody in particular' goes to every phone."""
    now = now if now is not None else time.time()
    rows = con.execute("SELECT * FROM outbox WHERE id>? AND (person=? OR person='') AND (expires IS NULL OR expires>?) "
                       "ORDER BY id LIMIT ?", (since, device["person"], now, limit)).fetchall()
    return [{"id": r["id"], "ts": r["ts"], "kind": r["kind"], "title": r["title"], "body": r["body"], "ref": r["ref"],
             "actions": json.loads(r["actions"]), "priority": r["priority"], "expires": r["expires"]} for r in rows]


def prune(cfg: dict, con, now: float | None = None) -> None:
    now = now if now is not None else time.time()
    con.execute("DELETE FROM outbox WHERE ts<?", (now - cfg["phone"]["keep_days"] * 86400,))
    con.commit()


def act(cfg: dict, con, device, mid: int, action: str, pin: str = "", now: float | None = None) -> dict:
    """The phone answered a message. Everything is checked here, not trusted from the phone."""
    now = now if now is not None else time.time()
    m = con.execute("SELECT * FROM outbox WHERE id=? AND (person=? OR person='')", (mid, device["person"])).fetchone()
    if m is None:
        return {"ok": False, "message": "That message is gone."}
    if m["kind"] == "suggestion" and action in ("accept", "dismiss", "wrong"):
        try:
            done = feedback.apply(con, cfg, int(m["ref"]), action, now)
        except (ValueError, KeyError):
            done = False
        return {"ok": done, "message": {"accept": "Added.", "dismiss": "Skipped.", "wrong": "Thanks, it will learn from that."}[action]
                if done else "That one was already answered."}
    if m["kind"] == "approval" and action == "approve":
        return approvals.approve(cfg, m["ref"], pin, now)
    if m["kind"] == "approval" and action == "deny":
        return approvals.deny(cfg, m["ref"])
    return {"ok": False, "message": "That doesn't apply to this message."}
