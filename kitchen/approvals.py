"""PIN approval for risky voice commands (unlock, open the garage, disarm, camera off, oven on).

A voice alone never does these. The flow:
  1. An enrolled voice asks ("hey kitchen, unlock the front door"). That only creates a one-time request.
  2. A message with a private, single-use link goes to that person's phone.
  3. On the phone they enter a PIN. Only then does the door move. The request expires in two minutes.

The PIN is checked against a salted scrypt hash kept in Windows Credential Manager, never in a file or in the
database. Three wrong tries cancel the request and lock all approvals for 15 minutes."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import time

from . import commands as K
from . import config as C
from .db import connect, kv_get, kv_set

log = logging.getLogger("kitchen.approvals")
SECRET = "approval-pin"
WORDS = {"unlock": "unlock", "lock": "lock", "open": "open", "close": "close", "arm": "arm", "disarm": "disarm",
         "on": "switch on", "off": "switch off", "set": "change", "up": "raise", "down": "lower"}


# ------------------------------------------------------------------------------------------ the PIN
def check_pin_format(pin: str) -> str:
    pin = (pin or "").strip()
    if not pin.isdigit() or not 6 <= len(pin) <= 12:
        raise ValueError("Use 6 to 12 digits.")
    if len(set(pin)) == 1 or pin in "0123456789012345" or pin in "9876543210987654":
        raise ValueError("That's too easy to guess. Avoid repeats and runs like 123456.")
    return pin


def _hash(pin: str, salt: bytes) -> str:
    return hashlib.scrypt(pin.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32).hex()


def pin_is_set() -> bool:
    return bool(C.get_secret(SECRET))


def set_pin(pin: str, current: str | None = None) -> None:
    pin = check_pin_format(pin)
    if pin_is_set() and not verify_pin(current or ""):
        raise ValueError("The current PIN isn't right.")
    salt = secrets.token_bytes(16)
    C.set_secret(SECRET, salt.hex() + "$" + _hash(pin, salt))


def clear_pin() -> None:
    try:
        import keyring

        keyring.delete_password("kitchen-assistant", SECRET)
    except Exception:
        pass


def verify_pin(pin: str) -> bool:
    stored = C.get_secret(SECRET)
    if not stored or "$" not in stored:
        return False
    salt, want = stored.split("$", 1)
    return hmac.compare_digest(_hash((pin or "").strip(), bytes.fromhex(salt)), want)


# ------------------------------------------------------------------------------------------ requests
def locked_for(con, now: float) -> float:
    """Seconds left on the lockout after too many wrong PINs, else 0."""
    return max(0.0, float(kv_get(con, "approval_locked_until", "0") or 0) - now)


def ready(cfg: dict) -> str | None:
    """Why approvals can't be used yet, in plain words, or None."""
    a = cfg["approvals"]
    if not a["enabled"]:
        return "PIN approvals are turned off."
    if not pin_is_set():
        return "No approval PIN is set yet. Set one on the Devices page."
    if not a["base_url"]:
        from . import phone
        from .db import connect

        con = connect(cfg)
        try:
            has_app = bool(phone.people_with_app(con))
        finally:
            con.close()
        if not has_app:
            return "No phone is set up for approvals yet. Pair the Kitchen app, or add the phone address, on the Devices page."
    return None


def label(action: str, device: str, value=None) -> str:
    extra = f" to {value:g}" if value is not None else ""
    return f"{WORDS.get(action, action)} the {device}{extra}"


def request(cfg: dict, device: str, action: str, spoken: str, value, who: str | None, now: float | None = None) -> str:
    """Create a one-time approval and send the link to the speaker's phone. Returns what to tell them."""
    now = now if now is not None else time.time()
    why = ready(cfg)
    if why:
        return f"I can't {label(action, device, value)} by voice yet. {why}"
    con = connect(cfg)
    try:
        if locked_for(con, now):
            return "Approvals are locked for a while after wrong PIN attempts."
        recent = con.execute("SELECT COUNT(*) c FROM approvals WHERE ts>?", (now - 600,)).fetchone()["c"]
        if recent >= 4:
            return "Too many approval requests in a short time. Try again in a few minutes."
        con.execute("UPDATE approvals SET status='replaced' WHERE status='pending'")  # only one open request at a time
        rid = secrets.token_urlsafe(18)
        con.execute("INSERT INTO approvals(id,ts,device,action,spoken,value,who,expires) VALUES(?,?,?,?,?,?,?,?)",
                    (rid, now, device, action, spoken, value, who or "", now + cfg["approvals"]["expires_s"]))
        con.commit()
    finally:
        con.close()
    from .notify import Notifier

    base = cfg["approvals"]["base_url"].rstrip("/")
    url = base + "/approve/" + rid if base else ""
    sent = Notifier(cfg).send_approval(who, "Approve with your PIN", f"Someone asked to {label(action, device, value)}. "
                                       "Only approve it if it was you.", url, rid)
    return ("Check your phone and enter your PIN to " + label(action, device, value) + "." if sent
            else "I couldn't reach your phone to ask for approval, so I did nothing.")


def _row(con, rid: str):
    return con.execute("SELECT * FROM approvals WHERE id=?", (rid,)).fetchone()


def info(cfg: dict, rid: str, now: float | None = None) -> dict | None:
    now = now if now is not None else time.time()
    con = connect(cfg)
    try:
        r = _row(con, rid)
        if r is None:
            return None
        live = r["status"] == "pending" and r["expires"] > now
        return {"live": live, "what": label(r["action"], r["device"], r["value"]), "who": r["who"],
                "seconds": max(0, int(r["expires"] - now)), "status": r["status"] if r["status"] != "pending" or live else "expired",
                "locked": int(locked_for(con, now))}
    finally:
        con.close()


def approve(cfg: dict, rid: str, pin: str, now: float | None = None) -> dict:
    """The phone sent a PIN. Check everything again, then act exactly once."""
    now = now if now is not None else time.time()
    a = cfg["approvals"]
    con = connect(cfg)
    try:
        wait = locked_for(con, now)
        if wait:
            return {"ok": False, "message": f"Locked for {int(wait // 60) + 1} more minutes after wrong PIN attempts."}
        r = _row(con, rid)
        if r is None or r["status"] != "pending":
            return {"ok": False, "message": "This request is no longer open."}
        if r["expires"] <= now:
            con.execute("UPDATE approvals SET status='expired' WHERE id=?", (rid,))
            con.commit()
            return {"ok": False, "message": "This request has expired. Ask again."}
        if not verify_pin(pin):
            fails = int(kv_get(con, "approval_fails", "0") or 0) + 1
            if fails >= a["max_wrong"]:
                kv_set(con, "approval_fails", "0")
                kv_set(con, "approval_locked_until", str(now + a["lockout_min"] * 60))
                con.execute("UPDATE approvals SET status='cancelled', note='too many wrong PINs' WHERE status='pending'")
                con.commit()
                log.warning("approval locked after %d wrong PINs", fails)
                return {"ok": False, "message": f"Too many wrong tries. Approvals are locked for {a['lockout_min']} minutes."}
            kv_set(con, "approval_fails", str(fails))
            return {"ok": False, "message": f"Wrong PIN. {a['max_wrong'] - fails} tries left."}
        # one-time: claim it before acting so a double tap can't run it twice
        claimed = con.execute("UPDATE approvals SET status='approved' WHERE id=? AND status='pending'", (rid,)).rowcount
        con.commit()
        if not claimed:
            return {"ok": False, "message": "This request is no longer open."}
        kv_set(con, "approval_fails", "0")
        msg = K.run_action(cfg, r["action"], r["spoken"], r["value"], approved=True)
        con.execute("UPDATE approvals SET note=? WHERE id=?", (msg, rid))
        con.commit()
        log.info("approved by PIN: %s -> %s", label(r["action"], r["device"], r["value"]), msg)
        return {"ok": msg.startswith("Done"), "message": msg}
    finally:
        con.close()


def deny(cfg: dict, rid: str) -> dict:
    con = connect(cfg)
    try:
        con.execute("UPDATE approvals SET status='denied' WHERE id=? AND status='pending'", (rid,))
        con.commit()
    finally:
        con.close()
    return {"ok": True, "message": "Cancelled. Nothing was done."}


def recent(cfg: dict, n: int = 10) -> list[dict]:
    con = connect(cfg)
    try:
        return [{"ts": r["ts"], "what": label(r["action"], r["device"], r["value"]), "who": r["who"], "status": r["status"], "note": r["note"]}
                for r in con.execute("SELECT * FROM approvals ORDER BY ts DESC LIMIT ?", (n,))]
    finally:
        con.close()
