"""Google Tasks and Google Calendar, using only your own Google account(s).

* Each person signs in once on this laptop. Their refresh token lives in Windows Credential Manager.
* Google Tasks cannot share a list between accounts, so "sharing" a list means each chosen person gets their own
  copy in their own Google Tasks. This program keeps the copies in step (ticking an item off in any of them, or
  in the dashboard, ticks it everywhere).
* An accepted suggestion with a date can be added to a calendar, optionally inviting family members.
Only list items and suggestion titles, notes and dates go to Google. Never anything that was said.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import logging
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import config as C
from . import lists as L
from .db import kv_get, kv_set

log = logging.getLogger("kitchen.google")

SCOPES = ["openid", "email",
          "https://www.googleapis.com/auth/tasks",
          "https://www.googleapis.com/auth/calendar.events",
          "https://www.googleapis.com/auth/calendar.calendarlist.readonly"]
DEFAULT_PREFS = {
    "lists": {},  # list name -> [people who get a copy in their Google Tasks]
    "calendar": {"auto": True, "kinds": ["event", "appointment", "reminder"], "calendar_id": "primary", "owner": "",
                 "invite": [], "extra_emails": [], "minutes": 60},
}
_PENDING: dict[str, dict] = {}  # OAuth attempts in progress: state -> details
_TOKENS: dict[str, tuple[str, float]] = {}  # person -> (access token, expiry)
_lock = threading.RLock()


class GoogleError(Exception):
    def __init__(self, message: str, status: int = 0, reconnect: bool = False):
        super().__init__(message)
        self.status, self.reconnect = status, reconnect


# ------------------------------------------------------------------------------------------ http
def _call(method: str, url: str, token: str | None = None, body: dict | None = None, form: dict | None = None,
          timeout: int = 25) -> dict:
    headers = {"Accept": "application/json"}
    data = None
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            j = json.loads(raw)
            err = j.get("error")
            msg = (err.get("message") if isinstance(err, dict) else j.get("error_description") or err) or raw
            if err == "invalid_grant":
                raise GoogleError("Google no longer accepts this sign-in. Connect the account again.", e.code, True)
        except ValueError:
            msg = raw[:200]
        raise GoogleError(str(msg), e.code, e.code in (401, 403) and "insufficient" not in str(msg).lower()) from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise GoogleError("Couldn't reach Google. It will try again later.") from e


# ------------------------------------------------------------------------------------------ client + accounts
def get_client() -> dict | None:
    raw = C.get_secret("google-client")
    try:
        j = json.loads(raw) if raw else None
    except ValueError:
        return None
    return j if j and j.get("id") and j.get("secret") else None


def set_client(client_id: str, client_secret: str) -> None:
    client_id, client_secret = client_id.strip(), client_secret.strip()
    if not client_id.endswith(".apps.googleusercontent.com"):
        raise ValueError("A client ID ends in .apps.googleusercontent.com. Copy it from the Google Cloud console.")
    if len(client_secret) < 10 or " " in client_secret:
        raise ValueError("That doesn't look like a client secret. Copy it from the same page as the client ID.")
    C.set_secret("google-client", json.dumps({"id": client_id, "secret": client_secret}))


def accounts(con) -> dict[str, str]:
    try:
        return json.loads(kv_get(con, "google_accounts") or "{}")
    except ValueError:
        return {}


def _set_accounts(con, a: dict) -> None:
    kv_set(con, "google_accounts", json.dumps(a))


def prefs(con) -> dict:
    try:
        saved = json.loads(kv_get(con, "google_prefs") or "{}")
    except ValueError:
        saved = {}
    out = json.loads(json.dumps(DEFAULT_PREFS))
    out["lists"] = saved.get("lists", {})
    out["calendar"].update(saved.get("calendar", {}))
    return out


def save_prefs(con, p: dict) -> None:
    kv_set(con, "google_prefs", json.dumps(p))


def _note(con, ok: bool, msg: str = "", person: str = "") -> None:
    kv_set(con, "google_status", json.dumps({"t": time.time(), "ok": ok, "msg": msg, "person": person}))


def last_status(con) -> dict:
    try:
        return json.loads(kv_get(con, "google_status") or "{}")
    except ValueError:
        return {}


# ------------------------------------------------------------------------------------------ OAuth (PKCE, loopback)
def begin_auth(cfg: dict, name: str, redirect_uri: str) -> str:
    client = get_client()
    if not client:
        raise GoogleError("Add your Google client ID and secret first.")
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(24)
    with _lock:
        for k in [k for k, v in _PENDING.items() if time.time() - v["t"] > 900]:
            _PENDING.pop(k)
        _PENDING[state] = {"name": name, "verifier": verifier, "redirect": redirect_uri, "t": time.time()}
    q = {"client_id": client["id"], "redirect_uri": redirect_uri, "response_type": "code", "scope": " ".join(SCOPES),
         "state": state, "code_challenge": challenge, "code_challenge_method": "S256", "access_type": "offline",
         "prompt": "consent select_account", "include_granted_scopes": "false"}
    return cfg["google"]["auth_url"] + "?" + urllib.parse.urlencode(q)


def finish_auth(cfg: dict, con, state: str, code: str) -> tuple[str, str]:
    with _lock:
        p = _PENDING.pop(state, None)
    if not p or time.time() - p["t"] > 900:
        raise GoogleError("That sign-in link expired. Start again from the dashboard.")
    client = get_client()
    tok = _call("POST", cfg["google"]["token_url"], form={
        "code": code, "client_id": client["id"], "client_secret": client["secret"], "redirect_uri": p["redirect"],
        "grant_type": "authorization_code", "code_verifier": p["verifier"]})
    refresh = tok.get("refresh_token")
    if not refresh:
        raise GoogleError("Google didn't return a long-lived sign-in. Remove Kitchen from your Google account's "
                          "third-party access page and connect again.")
    granted = set((tok.get("scope") or "").split())
    missing = [s for s in SCOPES[2:] if s not in granted]
    if missing:
        raise GoogleError("Some permissions were unticked on Google's screen. Connect again and leave them all ticked.")
    info = _call("GET", cfg["google"]["userinfo_url"], token=tok["access_token"])
    email = info.get("email", "")
    C.set_secret("google-token-" + p["name"].lower(), refresh)
    with _lock:
        _TOKENS[p["name"].lower()] = (tok["access_token"], time.time() + int(tok.get("expires_in", 3600)) - 60)
    a = accounts(con)
    a[p["name"]] = email
    _set_accounts(con, a)
    pr = prefs(con)
    if not pr["calendar"]["owner"]:
        pr["calendar"]["owner"] = p["name"]
        save_prefs(con, pr)
    _note(con, True)
    return p["name"], email


def disconnect(cfg: dict, con, name: str) -> None:
    a = accounts(con)
    real = next((n for n in a if n.lower() == name.lower()), None)
    if real is None:
        raise GoogleError("That person isn't connected.")
    refresh = C.get_secret("google-token-" + real.lower())
    if refresh:
        try:
            _call("POST", cfg["google"]["revoke_url"], form={"token": refresh})
        except GoogleError:
            pass
        try:
            import keyring

            keyring.delete_password("kitchen-assistant", "google-token-" + real.lower())
        except Exception:
            C.set_secret("google-token-" + real.lower(), "")
    _TOKENS.pop(real.lower(), None)
    a.pop(real)
    _set_accounts(con, a)
    con.execute("DELETE FROM gtasks WHERE person=?", (real,))
    con.execute("DELETE FROM gtasklists WHERE person=?", (real,))
    pr = prefs(con)
    for k in pr["lists"]:
        pr["lists"][k] = [x for x in pr["lists"][k] if x != real]
    pr["calendar"]["invite"] = [x for x in pr["calendar"]["invite"] if x != real]
    if pr["calendar"]["owner"] == real:
        pr["calendar"]["owner"] = next(iter(a), "")
        pr["calendar"]["calendar_id"] = "primary"
    save_prefs(con, pr)
    con.commit()


def access_token(cfg: dict, name: str) -> str:
    key = name.lower()
    with _lock:
        tok = _TOKENS.get(key)
        if tok and tok[1] > time.time():
            return tok[0]
    refresh, client = C.get_secret("google-token-" + key), get_client()
    if not refresh or not client:
        raise GoogleError(f"{name} needs to connect Google again.", reconnect=True)
    j = _call("POST", cfg["google"]["token_url"], form={
        "client_id": client["id"], "client_secret": client["secret"], "refresh_token": refresh, "grant_type": "refresh_token"})
    with _lock:
        _TOKENS[key] = (j["access_token"], time.time() + int(j.get("expires_in", 3600)) - 60)
    return j["access_token"]


def _api(cfg: dict, person: str, method: str, url: str, body: dict | None = None) -> dict:
    try:
        return _call(method, url, token=access_token(cfg, person), body=body)
    except GoogleError as e:
        if e.status == 401:  # stale access token
            _TOKENS.pop(person.lower(), None)
            return _call(method, url, token=access_token(cfg, person), body=body)
        raise


# ------------------------------------------------------------------------------------------ Tasks
def google_title(list_name: str) -> str:
    return "Kitchen: " + L.LABELS[list_name]


def _ensure_tasklist(cfg: dict, con, lname: str, person: str) -> str:
    row = con.execute("SELECT tasklist_id FROM gtasklists WHERE list=? AND person=?", (lname, person)).fetchone()
    base = cfg["google"]["tasks_base"]
    if row:
        try:
            _api(cfg, person, "GET", f"{base}/users/@me/lists/{row['tasklist_id']}")
            return row["tasklist_id"]
        except GoogleError as e:
            if e.status != 404:
                raise
            con.execute("DELETE FROM gtasklists WHERE list=? AND person=?", (lname, person))
            con.execute("DELETE FROM gtasks WHERE list=? AND person=?", (lname, person))
    title, page = google_title(lname), None
    while True:
        j = _api(cfg, person, "GET", f"{base}/users/@me/lists?maxResults=100" + (f"&pageToken={page}" if page else ""))
        hit = next((x for x in j.get("items", []) if x.get("title") == title), None)
        if hit:
            tid = hit["id"]
            break
        page = j.get("nextPageToken")
        if not page:
            tid = _api(cfg, person, "POST", f"{base}/users/@me/lists", {"title": title})["id"]
            break
    con.execute("INSERT OR REPLACE INTO gtasklists(list,person,tasklist_id) VALUES(?,?,?)", (lname, person, tid))
    con.commit()
    return tid


def _fetch_tasks(cfg: dict, person: str, tlid: str) -> dict[str, dict]:
    out, page = {}, None
    base = cfg["google"]["tasks_base"]
    while True:
        j = _api(cfg, person, "GET", f"{base}/lists/{tlid}/tasks?showCompleted=true&showHidden=true&maxResults=100"
                 + (f"&pageToken={page}" if page else ""))
        for t in j.get("items", []):
            out[t["id"]] = t
        page = j.get("nextPageToken")
        if not page:
            return out


def sync_list(cfg: dict, con, lname: str, people: list[str]) -> dict:
    """Two-way sync of one list with each person's own Google Tasks list. Returns counts."""
    base = cfg["google"]["tasks_base"]
    stats = {"created": 0, "updated": 0, "pulled": 0, "deleted": 0, "errors": []}
    items = L.read(cfg, lname)
    live: dict[str, tuple[str, dict]] = {}
    for p in people:
        try:
            tl = _ensure_tasklist(cfg, con, lname, p)
            live[p] = (tl, _fetch_tasks(cfg, p, tl))
        except GoogleError as e:
            stats["errors"].append((p, str(e), e.reconnect))
    rows = {(r["item"], r["person"]): r for r in con.execute("SELECT * FROM gtasks WHERE list=?", (lname,))}
    # 1) pull: a change made in Google reaches the local list
    changed = False
    for p, (tl, tasks) in live.items():
        for it in items:
            r = rows.get((L.ikey(it), p))
            if r is None or r["gone"]:
                continue
            t = tasks.get(r["task_id"])
            if t is None:
                con.execute("UPDATE gtasks SET gone=1 WHERE list=? AND item=? AND person=?", (lname, r["item"], p))
                continue
            g, last = t.get("status") == "completed", bool(r["done"])
            if g != last:
                new = g if it["done"] == last else (it["done"] or g)  # both changed: done wins
                if new != it["done"]:
                    it["done"], changed = new, True
                    stats["pulled"] += 1
    if changed:
        L.write(cfg, lname, items)
    # 2) push: local changes and new items reach every chosen person
    wanted = {L.ikey(it) for it in items}
    for p, (tl, tasks) in live.items():
        for it in items:
            k = L.ikey(it)
            r = rows.get((k, p))
            try:
                if r is None:
                    t = _api(cfg, p, "POST", f"{base}/lists/{tl}/tasks",
                             {"title": it["text"] + (f" ({it['store']})" if it.get("store") else ""),
                              "notes": ", ".join(x for x in (it.get("store"), f"aisle {it['aisle']}" if it.get("aisle") else "") if x)
                              + ("\n" if it.get("store") or it.get("aisle") else "") + "Added by Kitchen"
                              + (f" on {it['date']}" if it["date"] else "")})
                    if it["done"]:
                        _api(cfg, p, "PATCH", f"{base}/lists/{tl}/tasks/{t['id']}", {"status": "completed"})
                    con.execute("INSERT OR REPLACE INTO gtasks(list,item,person,task_id,done) VALUES(?,?,?,?,?)",
                                (lname, k, p, t["id"], int(it["done"])))
                    stats["created"] += 1
                elif not r["gone"]:
                    t = tasks.get(r["task_id"])
                    if t is not None and (t.get("status") == "completed") != it["done"]:
                        _api(cfg, p, "PATCH", f"{base}/lists/{tl}/tasks/{r['task_id']}",
                             {"status": "completed"} if it["done"] else {"status": "needsAction", "completed": None})
                        stats["updated"] += 1
                    con.execute("UPDATE gtasks SET done=? WHERE list=? AND item=? AND person=?",
                                (int(it["done"]), lname, k, p))
            except GoogleError as e:
                stats["errors"].append((p, str(e), e.reconnect))
        for (k, person), r in rows.items():  # items removed from the local list disappear from Google too
            if person == p and k not in wanted:
                try:
                    _api(cfg, p, "DELETE", f"{base}/lists/{tl}/tasks/{r['task_id']}")
                except GoogleError as e:
                    if e.status != 404:
                        stats["errors"].append((p, str(e), e.reconnect))
                        continue
                con.execute("DELETE FROM gtasks WHERE list=? AND item=? AND person=?", (lname, k, p))
                stats["deleted"] += 1
    con.commit()
    return stats


def set_sharing(cfg: dict, con, lname: str, people: list[str]) -> dict:
    if lname not in L.NAMES:
        raise GoogleError("Unknown list.")
    acc = accounts(con)
    people = [next(n for n in acc if n.lower() == p.lower()) for p in people if p.lower() in {n.lower() for n in acc}]
    pr = prefs(con)
    dropped = [p for p in pr["lists"].get(lname, []) if p not in people]
    if people:
        pr["lists"][lname] = people
    else:
        pr["lists"].pop(lname, None)
    save_prefs(con, pr)
    for p in dropped:  # stop tracking; their copy stays in their Google Tasks
        con.execute("DELETE FROM gtasks WHERE list=? AND person=?", (lname, p))
        con.execute("DELETE FROM gtasklists WHERE list=? AND person=?", (lname, p))
    con.commit()
    return sync_all(cfg, con, only=lname) if people else {"created": 0}


def sync_all(cfg: dict, con, only: str | None = None) -> dict:
    """Run by the 15-minute 'remind' task and after list changes. Never raises."""
    pr, total = prefs(con), {"created": 0, "updated": 0, "pulled": 0, "deleted": 0, "errors": []}
    if not accounts(con):
        return total
    for lname, people in pr["lists"].items():
        if only and lname != only:
            continue
        try:
            s = sync_list(cfg, con, lname, people)
        except Exception as e:  # keep the other lists going
            log.exception("sync of %s failed", lname)
            s = {"errors": [("", str(e), False)]}
        for k in ("created", "updated", "pulled", "deleted"):
            total[k] += s.get(k, 0)
        total["errors"] += s["errors"]
    try:
        total["events"] = retry_pending_events(cfg, con)
    except Exception:
        log.exception("retrying calendar events failed")
    if total["errors"]:
        p, msg, _ = total["errors"][0]
        _note(con, False, msg, p)
    else:
        _note(con, True)
    return total


# ------------------------------------------------------------------------------------------ Calendar
def calendars(cfg: dict, con) -> list[dict]:
    owner = prefs(con)["calendar"]["owner"]
    if not owner:
        return []
    j = _api(cfg, owner, "GET", cfg["google"]["calendar_base"] + "/users/me/calendarList?minAccessRole=writer")
    return [{"id": c["id"], "name": c.get("summaryOverride") or c.get("summary", c["id"]), "primary": bool(c.get("primary"))}
            for c in j.get("items", [])]


def _times(due: str, minutes: int) -> tuple[dict, dict]:
    if len(due) <= 10:
        d = dt.date.fromisoformat(due)
        return {"date": d.isoformat()}, {"date": (d + dt.timedelta(days=1)).isoformat()}
    s = dt.datetime.fromisoformat(due)
    s = s.astimezone() if s.tzinfo is None else s
    return {"dateTime": s.isoformat()}, {"dateTime": (s + dt.timedelta(minutes=minutes)).isoformat()}


def event_for(con, sid: int) -> dict | None:
    r = con.execute("SELECT * FROM gevents WHERE suggestion_id=?", (sid,)).fetchone()
    return dict(r) if r else None


def create_event(cfg: dict, con, s, when: str | None = None) -> dict:
    """Put a suggestion on the calendar. `s` is a suggestions row. Safe to call twice."""
    have = event_for(con, s["id"])
    if have:
        return have
    cal = prefs(con)["calendar"]
    acc = accounts(con)
    owner = cal["owner"] if cal["owner"] in acc else next(iter(acc), "")
    if not owner:
        raise GoogleError("Connect a Google account first.")
    due = when or s["due"]
    if not due:
        raise GoogleError("This one has no date yet. Pick one to add it to the calendar.")
    start, end = _times(due, int(cal["minutes"]))
    emails = [acc[n] for n in cal["invite"] if n in acc and n != owner] + list(cal["extra_emails"])
    body = {"summary": s["title"], "description": (s["body"] + "\n\n" if s["body"] else "") + "Added by Kitchen",
            "start": start, "end": end, "reminders": {"useDefault": True}}
    if emails:
        body["attendees"] = [{"email": e} for e in dict.fromkeys(emails)]
    url = f"{cfg['google']['calendar_base']}/calendars/{urllib.parse.quote(cal['calendar_id'], safe='')}/events"
    if emails:
        url += "?sendUpdates=all"
    ev = _api(cfg, owner, "POST", url, body)
    con.execute("INSERT OR REPLACE INTO gevents(suggestion_id,event_id,calendar_id,owner,link,created) VALUES(?,?,?,?,?,?)",
                (s["id"], ev["id"], cal["calendar_id"], owner, ev.get("htmlLink"), time.time()))
    con.commit()
    return event_for(con, s["id"])


def _pending(con) -> list[int]:
    try:
        return json.loads(kv_get(con, "google_pending_events") or "[]")
    except ValueError:
        return []


def retry_pending_events(cfg: dict, con) -> int:
    done, keep = 0, []
    for sid in _pending(con):
        s = con.execute("SELECT * FROM suggestions WHERE id=?", (sid,)).fetchone()
        if not s or event_for(con, sid):
            continue
        try:
            create_event(cfg, con, s)
            done += 1
        except GoogleError as e:
            if not e.reconnect:
                keep.append(sid)
    kv_set(con, "google_pending_events", json.dumps(keep))
    return done


def on_accept(cfg: dict, con, s) -> None:
    """Called when a suggestion is accepted (from the dashboard or the phone). Never raises."""
    try:
        if not accounts(con):
            return
        cal = prefs(con)["calendar"]
        if cal["auto"] and s["kind"] in cal["kinds"] and s["due"] and not event_for(con, s["id"]):
            try:
                create_event(cfg, con, s)
            except GoogleError as e:
                log.warning("calendar add failed: %s", e)
                _note(con, False, str(e), cal["owner"])
                if not e.reconnect:
                    kv_set(con, "google_pending_events", json.dumps(_pending(con) + [s["id"]]))
        kind_list = {"grocery": "grocery", "gift": "gifts", "event": "events", "reminder": "reminders",
                     "appointment": "reminders", "habit": "habits"}.get(s["kind"])
        if kind_list and prefs(con)["lists"].get(kind_list):
            sync_all(cfg, con, only=kind_list)
    except Exception:
        log.exception("google follow-up after accept failed")
