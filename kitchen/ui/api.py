"""Everything the dashboard shows or changes, as plain functions (the HTTP layer in server.py just routes to these)."""
from __future__ import annotations

import datetime as dt
import json
import re
import threading
import time

from .. import commands as K
from .. import config as C
from .. import feedback, lists as L, speakers as S, state as ST, tv as TV
from ..analyze import _recurring, purge as purge_transcript
from ..config import data_path, day_of
from ..llm import _rate, choose_backend

LIST_NAMES = L.NAMES
KINDS = ["grocery", "gift", "event", "reminder", "appointment", "habit"]


class ApiError(Exception):
    def __init__(self, message: str, code: int = 400):
        super().__init__(message)
        self.code = code


# ------------------------------------------------------------------------------------------ time helpers
def _day_bounds(day: str | None, now: float) -> tuple[float, float]:
    d = dt.date.fromisoformat(day) if day else dt.date.fromtimestamp(now)
    start = dt.datetime.combine(d, dt.time.min).timestamp()
    return start, start + 86400


def _merge(intervals: list[list[float]]) -> list[list[float]]:
    out: list[list[float]] = []
    for s, e in sorted(intervals):
        if out and s <= out[-1][1]:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return out


# ------------------------------------------------------------------------------------------ timeline
def timeline(cfg: dict, con, day: str | None = None, now: float | None = None) -> dict:
    """The day strip: when it listened, when the TV was on, when guests were around, and what it did."""
    now = now if now is not None else time.time()
    d0, d1 = _day_bounds(day, now)
    st = ST.read_state(cfg)
    alive = ST.listener_alive(st, now)
    horizon = min(d1, now)
    evs = con.execute("SELECT ts,kind,detail FROM events WHERE ts>=? AND ts<? ORDER BY ts, id",
                      (d0 - 3 * 86400, d1)).fetchall()

    listening: list[dict] = []
    running, state_on, paused_from, open_at = False, False, None, None
    tv_bands: list[list[float]] = []
    tv_open = None
    guest_raw: list[list[float]] = []

    def close_listen(at: float) -> None:
        nonlocal open_at
        if open_at is not None:
            listening.append({"s": open_at, "e": at, "kind": "listening"})
            open_at = None

    for e in evs:
        ts, kind, detail = e["ts"], e["kind"], e["detail"]
        if kind == "capture_start":
            running = True
        elif kind == "capture_end":
            running = False
            close_listen(ts)
            if paused_from is not None:
                listening.append({"s": paused_from, "e": ts, "kind": "paused"})
                paused_from = None
        elif kind == "listen":
            if paused_from is not None and detail != "paused":
                listening.append({"s": paused_from, "e": ts, "kind": "paused"})
                paused_from = None
            state_on = detail == "on"
            if detail == "paused" and running:
                paused_from = ts
        elif kind == "tv_on":
            tv_open = tv_open if tv_open is not None else ts
        elif kind == "tv_off" and tv_open is not None:
            tv_bands.append([tv_open, ts])
            tv_open = None
        elif kind == "guest":
            try:
                guest_raw.append([ts, float(detail)])
            except ValueError:
                pass
        if running and state_on and open_at is None:
            open_at = ts
        elif not (running and state_on):
            close_listen(ts)
    end_now = now if alive else min(now, st.get("ts", now))
    if open_at is not None:
        listening.append({"s": open_at, "e": end_now, "kind": "listening"})
    if paused_from is not None:
        listening.append({"s": paused_from, "e": now, "kind": "paused"})
    if tv_open is not None:
        tv_bands.append([tv_open, now])

    def clip(items, key=lambda x: x):
        out = []
        for it in items:
            s, e = key(it)
            s, e = max(s, d0), min(e, d1, horizon)
            if e > s:
                out.append((it, s, e))
        return out

    lanes_listening = [{"s": s, "e": e, "kind": it["kind"]} for it, s, e in clip(listening, lambda x: (x["s"], x["e"]))]
    lanes_tv = [{"s": s, "e": e} for _, s, e in clip(_merge(tv_bands), lambda x: (x[0], x[1]))]
    lanes_guests = [{"s": s, "e": e} for _, s, e in clip(_merge(guest_raw), lambda x: (x[0], x[1]))]

    marks = []
    for r in con.execute("SELECT created,kind,title,status FROM suggestions WHERE created>=? AND created<? "
                         "AND status!='held' ORDER BY created", (d0, d1)):
        marks.append({"t": r["created"], "kind": "suggestion", "label": r["title"], "sub": r["kind"], "status": r["status"]})
    for e in evs:
        if e["kind"] == "command" and d0 <= e["ts"] < min(d1, now + 1):
            marks.append({"t": e["ts"], "kind": "command", "label": e["detail"]})
    marks.sort(key=lambda m: m["t"])
    return {"start": d0, "end": d1, "now": now, "alive": alive,
            "lanes": {"listening": lanes_listening, "tv": lanes_tv, "guests": lanes_guests}, "marks": marks}


def _total(bands: list[dict], kind: str | None = None) -> float:
    return sum(b["e"] - b["s"] for b in bands if kind is None or b.get("kind") == kind)


# ------------------------------------------------------------------------------------------ status
def status(cfg: dict, con, now: float | None = None) -> dict:
    now = now if now is not None else time.time()
    st = ST.read_state(cfg)
    alive = ST.listener_alive(st, now)
    c = cfg["commands"]
    paused_until = None
    try:
        pj = json.loads(data_path(cfg, "pause.json").read_text())
        u = pj.get("until")
        if u is None:
            paused_until = "indefinite"
        elif u > now:
            paused_until = u
    except (OSError, ValueError):
        pass
    tl = timeline(cfg, con, None, now)
    counts = {r["status"]: r["c"] for r in con.execute(
        "SELECT status,COUNT(*) c FROM suggestions WHERE day=? GROUP BY status", (day_of(now),))}
    enrolled = [r["name"] for r in con.execute("SELECT DISTINCT name FROM voices ORDER BY name")]
    waiting = con.execute("SELECT COUNT(*) c FROM suggestions WHERE status='sent' AND created>=?",
                          (now - 7 * 86400,)).fetchone()["c"]
    reason = st.get("reason") if alive else "stopped"
    if paused_until and reason == "on":
        reason = "paused"
    return {
        "alive": alive, "reason": reason, "listening": bool(alive and st.get("listening")),
        "paused_until": paused_until, "hours": cfg["capture"]["active_hours"],
        "tv": {"configured": bool(cfg["tv"]["sources"]), "on": bool(st.get("tv_on")) and alive,
               "muted": bool(st.get("tv_muted")) and alive, "mode": cfg["tv"]["mode"]},
        "guest_until": st.get("guest_until", 0) if st.get("guest_until", 0) > now else None,
        "enrolled": enrolled,
        "wake": {"enabled": bool(c["enabled"] and c["wake"]), "phrase": c["wake"]},
        "waiting": waiting,
        "today": {
            "sent": sum(n for k, n in counts.items() if k != "held"), "held": counts.get("held", 0),
            "cap": cfg["analysis"]["daily_cap"],
            "commands": sum(1 for m in tl["marks"] if m["kind"] == "command"),
            "listening_s": _total(tl["lanes"]["listening"], "listening"), "tv_s": _total(tl["lanes"]["tv"]),
            "guest_s": _total(tl["lanes"]["guests"]),
        },
        "household": cfg.get("ui", {}).get("household", ""),
        "google": bool(_g().accounts(con)),
        "now": now, "demo": bool(cfg.get("_demo")), "dry_run": bool(cfg["general"].get("dry_run")),
        "away_until": (lambda u: u if u > now else None)(_away_until(con)),
        "health": _health_summary(cfg),
    }


def _health_summary(cfg: dict) -> dict:
    from .. import health

    if cfg.get("_demo"):
        return {"t": time.time() - 120, "fail": 0, "warn": 1, "first": ""}
    return health.summary(cfg, running_dashboard=True)


# ------------------------------------------------------------------------------------------ suggestions
def suggestions(con, status_filter: str | None = None, limit: int = 60, now: float | None = None) -> list[dict]:
    now = now if now is not None else time.time()
    q = "SELECT id,created,kind,key,title,body,due,status,source,hide_from FROM suggestions"
    args: list = []
    if status_filter == "open":
        q += " WHERE status IN ('sent','held','dryrun') AND created>=?"
        args.append(now - 7 * 86400)
    elif status_filter:
        q += " WHERE status=?"
        args.append(status_filter)
    q += " ORDER BY created DESC LIMIT ?"
    args.append(min(int(limit), 200))
    rows = [dict(r) for r in con.execute(q, args)]
    ev = {r["suggestion_id"]: r["link"] for r in con.execute("SELECT suggestion_id, link FROM gevents")}
    for r in rows:
        r["on_calendar"] = r["id"] in ev
        r["cal_link"] = ev.get(r["id"])
    return rows


def react(cfg: dict, con, sid: int, action: str, now: float | None = None) -> dict:
    if action not in ("accept", "dismiss", "wrong"):
        raise ApiError("unknown action")
    if not feedback.apply(con, cfg, sid, action, now):
        raise ApiError("that suggestion was already answered", 409)
    return {"ok": True}


# ------------------------------------------------------------------------------------------ lists
def _read_list(cfg: dict, name: str) -> list[dict]:
    if name not in L.NAMES:
        raise ApiError("unknown list", 404)
    return L.read(cfg, name)


def _write_list(cfg: dict, name: str, items: list[dict]) -> None:
    L.write(cfg, name, items)


def _sync_later(cfg: dict, name: str) -> None:
    """Push a list change to Google in the background so the page stays quick."""
    from .. import google
    from ..db import connect

    def job() -> None:
        con = connect(cfg)
        try:
            if google.prefs(con)["lists"].get(name):
                google.sync_all(cfg, con, only=name)
        finally:
            con.close()

    threading.Thread(target=job, daemon=True).start()


def _priced(cfg: dict, con, name: str, items: list[dict]) -> list[dict]:
    if name == "grocery" and con is not None:
        from .. import shopping

        for it in items:
            it["price"] = shopping.price_of(con, it["text"], it["store"])
    return items


def lists_get(cfg: dict, con=None) -> dict:
    return {n: _priced(cfg, con, n, _read_list(cfg, n)) for n in LIST_NAMES}


def lists_meta(cfg: dict, con) -> dict:
    return {"stores": L.known_stores(cfg, con), "aisles": L.known_aisles(con)}


def list_edit(cfg: dict, name: str, op: str, i: int | None = None, text: str | None = None, store: str | None = None,
              aisle: str | None = None, con=None, price=None) -> dict:
    from ..db import connect

    own = con is None
    con = con or connect(cfg)
    try:
        items = _read_list(cfg, name)
        note = ""
        if op == "add":
            text = (text or "").strip()
            if not text or len(text) > 140:
                raise ApiError("write the item in 1 to 140 characters")
            action, it = L.add_or_restock(cfg, name, text, store or "", aisle or "", con=con)
            note = {"added": "Added", "already": f"{it['text']} is already on the list",
                    "restocked": f"{it['text']} is back on the list", "assigned": f"Set the store for {it['text']}"}[action]
        else:
            if i is None or not 0 <= i < len(items):
                raise ApiError("no such item", 404)
            if op == "price":
                from .. import shopping

                try:
                    if price in (None, ""):
                        shopping.clear_price(con, items[i]["text"], items[i]["store"])
                    else:
                        shopping.set_price(con, items[i]["text"], items[i]["store"], price)
                except ValueError as e:
                    raise ApiError(str(e)) from e
                return {"items": _priced(cfg, con, name, _read_list(cfg, name)), "note": "", **lists_meta(cfg, con)}
            if op == "toggle":
                items[i]["done"] = not items[i]["done"]
            elif op == "remove":
                items.pop(i)
            elif op == "edit":
                it = items[i]
                if text is not None:
                    t = L.clean(text, 140)
                    if not t:
                        raise ApiError("the item can't be empty")
                    it["text"] = t
                if store is not None:
                    it["store"] = L.canon_store(store, L.known_stores(cfg, con)) if store.strip() else ""
                if aisle is not None:
                    it["aisle"] = L.clean(aisle, 40)
                L.remember(con, it["text"], it["store"], it["aisle"])
            else:
                raise ApiError("unknown operation")
            _write_list(cfg, name, items)
        if name == "grocery" and op == "toggle":
            from .. import fridge

            fridge.note_bought(cfg, con)  # ticked off = bought: starts the clock on what goes in the fridge
        _sync_later(cfg, name)
        return {"items": _priced(cfg, con, name, _read_list(cfg, name)), "note": note, **lists_meta(cfg, con)}
    finally:
        if own:
            con.close()


# ------------------------------------------------------------------------------------------ recipes
def recipes_get(cfg: dict) -> list[dict]:
    from .. import recipes as R

    out = []
    for r in R.load(cfg):
        p = R.plan(cfg, r["ingredients"])
        out.append({**r, "need": [i["item"] for i in p["need"]], "have": [i["item"] for i in p["have"]]})
    return out


def recipe_save(cfg: dict, b: dict) -> dict:
    from .. import recipes as R

    try:
        rec = R.validate(b.get("name", ""), b.get("ingredients"), b.get("notes", ""))
    except ValueError as e:
        raise ApiError(str(e)) from e
    R.upsert(cfg, rec, b.get("old_name"))
    return {"ok": True}


def recipe_delete(cfg: dict, name: str) -> dict:
    from .. import recipes as R

    if not R.delete(cfg, name):
        raise ApiError("no such recipe", 404)
    return {"ok": True}


def recipe_add(cfg: dict, con, name: str, staples: bool = False) -> dict:
    from .. import recipes as R

    rec = R.find(cfg, name or "")
    if not rec:
        raise ApiError("no such recipe", 404)
    out = R.apply(cfg, con, rec, include_staples=bool(staples))
    if out["added"]:
        _sync_later(cfg, "grocery")
    return out


# ------------------------------------------------------------------------------------------ people & voices
ENROLL = {"state": "idle", "name": None, "elapsed": 0, "total": 0, "message": "", "quality": None}
_enroll_lock = threading.Lock()


def people(cfg: dict, con) -> dict:
    samples = S.load_samples(con)
    rows = []
    for name, E in samples.items():
        last = con.execute("SELECT MAX(created) m FROM voices WHERE name=?", (name,)).fetchone()["m"]
        rows.append({"name": name, "samples": len(E), "last_enrolled": last,
                     "phone_code": next((t for n, t in cfg["people"].items() if n.lower() == name.lower()), None)})
    cal = S.calibrate(samples) if samples else None
    return {"people": rows, "calibration": cal, "enroll": dict(ENROLL),
            "thresholds": {"match": cfg["speakers"]["match_threshold"], "reject": cfg["speakers"]["reject_threshold"]}}


def forget_voice(cfg: dict, con, name: str) -> dict:
    n = S.delete_voice(con, name)
    if not n:
        raise ApiError("no voice by that name", 404)
    return {"deleted": n}


def start_enroll(cfg: dict, name: str, seconds: int = 60, record=None) -> dict:
    """Record on the laptop's microphone in the background. `record` is injectable for tests."""
    try:
        name = S.valid_name((name or "").strip())
    except ValueError as e:
        raise ApiError(str(e)) from e
    seconds = max(30, min(int(seconds), 120))
    with _enroll_lock:
        if ENROLL["state"] in ("recording", "processing"):
            raise ApiError("a recording is already running", 409)
        ENROLL.update(state="recording", name=name, elapsed=0, total=seconds, message="", quality=None)

    def job() -> None:
        from ..db import connect

        try:
            audio = record(seconds, lambda t: ENROLL.update(elapsed=t)) if record else _record_mic(cfg, seconds)
            ENROLL.update(state="processing", elapsed=seconds)
            con = connect(cfg)
            clips = S.speech_clips(audio, cfg["capture"]["min_rms"])
            total = sum(len(c) for c in clips) / S.SR
            if len(clips) < 5 or total < 20:
                ENROLL.update(state="error", message=f"Only {total:.0f} seconds of clear speech were heard. "
                              "Try again and keep talking, a little closer to the microphone.")
                return
            ident = S.SpeakerID(cfg, con)
            S.add_voice(con, name, [ident.embed(c) for c in clips])
            C.ensure_person_topic(name)
            quality = S.calibrate(S.load_samples(con))
            ENROLL.update(state="done", message=f"Saved {len(clips)} clips ({total:.0f} s of speech).", quality=quality)
        except Exception as e:  # microphone busy, model missing...
            ENROLL.update(state="error", message=f"Could not record: {e}")

    threading.Thread(target=job, daemon=True).start()
    return dict(ENROLL)


def _record_mic(cfg: dict, seconds: int):
    import sounddevice as sd

    out = sd.rec(int(seconds * S.SR), samplerate=S.SR, channels=1, dtype="float32", device=cfg["capture"]["device"] or None)
    t0 = time.time()
    while time.time() - t0 < seconds:
        ENROLL["elapsed"] = int(time.time() - t0)
        time.sleep(0.25)
    sd.wait()
    return out[:, 0]


# ------------------------------------------------------------------------------------------ devices & voice commands
def _describe(src: dict) -> str:
    return src.get("host") or src.get("entity") or src.get("url") or " ".join(src.get("cmd", []))[:40] or ""


def devices(cfg: dict) -> dict:
    c = cfg["commands"]
    return {
        "protected": [d["name"] for d in c["devices"] if d.get("protected")],
        "tv_sources": [{"name": s.get("name"), "type": s.get("type"), "where": _describe(s)} for s in cfg["tv"]["sources"]],
        "tv_mode": cfg["tv"]["mode"],
        "devices": [{"name": d["name"], "type": d.get("type"), "where": _describe(d), "aliases": d.get("aliases", []),
                     "protected": bool(d.get("protected"))}
                    for d in c["devices"]],
        "controllable": [d["name"] for d in K.build_devices(cfg)],
        "wake": {"enabled": bool(c["enabled"]), "phrase": c["wake"], "aliases": c["wake_aliases"], "who": c["who"]},
        "source_types": sorted(TV.SOURCES), "device_types": sorted(K.control.CAPABLE),
    }


def tv_test(cfg: dict) -> dict:
    mon = TV.TvMonitor(cfg)
    res = mon.poll_once()
    return {"results": [{"name": s.get("name") or s.get("type"), "on": r.on, "muted": r.muted, "detail": r.detail}
                        for s, r in res], "audible": mon.audible()}


def tv_add(cfg: dict, src: dict) -> dict:
    try:
        name = TV.add_source(_clean_src(src))
    except ValueError as e:
        raise ApiError(str(e)) from e
    return {"name": name}


def device_add(cfg: dict, src: dict) -> dict:
    try:
        return {"name": K.add_device(_clean_src(src, keep=("name", "aliases")))}
    except ValueError as e:
        raise ApiError(str(e)) from e


_ALLOWED_SRC = {"type", "name", "host", "port", "url", "entity", "path", "gen", "channel", "threshold_w", "above",
                "on_values", "on_regex", "cmd", "cmd_on", "cmd_off", "url_on", "url_off", "aliases", "control", "protected",
                "cmd_lock", "cmd_unlock", "cmd_open", "cmd_close", "cmd_arm", "cmd_disarm",
                "url_lock", "url_unlock", "url_open", "url_close", "url_arm", "url_disarm"}


def _clean_src(src: dict, keep=()) -> dict:
    import shlex

    out = {}
    for k, v in src.items():
        if k not in _ALLOWED_SRC or v in (None, "", []):
            continue
        if k == "protected":
            v = bool(v)
        if (k == "cmd" or k.startswith("cmd_")) and isinstance(v, str):
            v = shlex.split(v)
        if k == "aliases" and isinstance(v, str):
            v = [a.strip() for a in v.split(",") if a.strip()]
        if k in ("on_values",) and isinstance(v, str):
            v = [a.strip() for a in v.split(",") if a.strip()]
        if k in ("threshold_w", "above"):
            v = float(v)
        if k in ("port", "channel"):
            v = int(v)
        out[k] = v
    return out


def remove_block(cfg: dict, header: str, name: str) -> dict:
    if not C.remove_block(header, name):
        raise ApiError("nothing by that name", 404)
    return {"removed": name}


def wake_set(cfg: dict, phrase: str | None, aliases: list[str] | None, enabled: bool | None) -> dict:
    if phrase is not None:
        try:
            C.set_local("commands", "wake", K.validate_wake(phrase))
        except ValueError as e:
            raise ApiError(str(e)) from e
    if aliases is not None:
        C.set_local("commands", "wake_aliases", [K.normalize(a) for a in aliases if K.normalize(a)])
    if enabled is not None:
        C.set_local("commands", "enabled", bool(enabled))
    return devices(C.load())["wake"]


def wake_test(cfg: dict, text: str) -> dict:
    c = cfg["commands"]
    nt = K.normalize(text)
    body = K.match_wake(nt, [c["wake"], *c["wake_aliases"]], c["match_threshold"]) if c["wake"] else None
    if body is None:
        return {"wake": False}
    intent = K.parse_intent(body)
    if intent is None:
        return {"wake": True, "understood": False, "remainder": body}
    on, spoken = intent
    dev = K.find_device(spoken, K.build_devices(cfg))
    return {"wake": True, "understood": True, "on": on, "spoken": spoken, "device": dev["name"] if dev else None}


# ------------------------------------------------------------------------------------------ insights
def insights(cfg: dict, con, now: float | None = None) -> dict:
    now = now if now is not None else time.time()
    days = [(dt.date.fromtimestamp(now) - dt.timedelta(days=i)).isoformat() for i in range(13, -1, -1)]
    per_day = {d: {k: 0 for k in KINDS} for d in days}
    for r in con.execute("SELECT day,kind,COUNT(*) c FROM suggestions WHERE day>=? AND status!='held' GROUP BY day,kind",
                         (days[0],)):
        if r["day"] in per_day and r["kind"] in per_day[r["day"]]:
            per_day[r["day"]][r["kind"]] = r["c"]
    res = {r["status"]: r["c"] for r in con.execute(
        "SELECT status,COUNT(*) c FROM suggestions WHERE created>=? GROUP BY status", (now - 30 * 86400,))}
    answered = sum(res.get(k, 0) for k in ("accepted", "dismissed", "wrong"))
    t = con.execute("SELECT COUNT(*) n, COALESCE(SUM(label),0) r FROM training").fetchone()
    claude_rate, n_claude = _rate(con, "claude", 40)
    local_rate, n_local = _rate(con, "local", 20)
    filt = data_path(cfg, "filter.joblib")
    return {
        "days": days, "per_day": per_day, "kinds": KINDS,
        "answers": {"accepted": res.get("accepted", 0), "dismissed": res.get("dismissed", 0),
                    "wrong": res.get("wrong", 0), "waiting": res.get("sent", 0)},
        "accept_rate": (res.get("accepted", 0) / answered) if answered else None,
        "learning": {"examples": t["n"], "relevant": int(t["r"]), "not_relevant": t["n"] - int(t["r"]),
                     "needed": cfg["training"]["min_examples"], "filter_trained": filt.exists(),
                     "filter_updated": filt.stat().st_mtime if filt.exists() else None,
                     "brain_now": choose_backend(con, cfg), "mode": cfg["analysis"]["backend"],
                     "claude": {"rate": claude_rate if n_claude else None, "n": n_claude},
                     "local": {"rate": local_rate if n_local else None, "n": n_local}},
        "recurring": [{"key": k, "days": n} for k, n in _recurring(con, now)],
    }


def train_now(cfg: dict, con) -> dict:
    from .. import train

    return train.train(con, cfg)


# ------------------------------------------------------------------------------------------ settings
SETTINGS = [
    {"key": "capture.active_hours", "label": "Listening hours", "kind": "text", "restart": True,
     "help": "It only listens between these times (24-hour, for example 06:00-22:00).", "pattern": r"\d\d:\d\d-\d\d:\d\d"},
    {"key": "speakers.guests", "label": "When guests are around", "kind": "choice", "restart": True,
     "options": {"silent": "Go quiet while guests talk", "drop_guest_only": "Ignore guest voices only",
                 "label": "Keep everything, label guests"}},
    {"key": "tv.mode", "label": "When the TV is on", "kind": "choice", "restart": True,
     "options": {"drop_unknown": "Only keep household voices", "flag_only": "Keep everything, mark it as TV",
                 "ignore": "Do nothing special"}},
    {"key": "analysis.daily_cap", "label": "Suggestions per day, at most", "kind": "int", "min": 1, "max": 10, "restart": False},
    {"key": "analysis.per_run_max", "label": "Suggestions per check, at most", "kind": "int", "min": 1, "max": 5, "restart": False},
    {"key": "analysis.notify_hours", "label": "Send notifications between", "kind": "text", "restart": False,
     "pattern": r"\d\d:\d\d-\d\d:\d\d"},
    {"key": "analysis.retention_days", "label": "Delete heard text after (days)", "kind": "int", "min": 1, "max": 30,
     "restart": False},
    {"key": "analysis.backend", "label": "Who does the thinking", "kind": "choice", "restart": False,
     "options": {"auto": "Automatic: Claude first, then the local model", "claude": "Claude only", "ollama": "Local model only"}},
    {"key": "fridge.backend", "label": "Who reads the fridge photos", "kind": "choice", "restart": False,
     "options": {"auto": "Automatic: Claude first, then the local model", "claude": "Claude only", "ollama": "Local model only"}},
    {"key": "fridge.max_scans_per_day", "label": "Fridge photos per day, at most", "kind": "int", "min": 1, "max": 48, "restart": False},
    {"key": "fridge.expiry_notify_days", "label": "Warn about printed dates this many days ahead (0 = never)", "kind": "int", "min": 0, "max": 7, "restart": False},
    {"key": "commands.temp_min", "label": "Lowest temperature voice may set", "kind": "int", "min": 40, "max": 90, "restart": True},
    {"key": "commands.temp_max", "label": "Highest temperature voice may set", "kind": "int", "min": 50, "max": 100, "restart": True},
    {"key": "speech.hours", "label": "Speak only between", "kind": "text", "restart": False, "pattern": r"\d\d:\d\d-\d\d:\d\d"},
    {"key": "speech.volume", "label": "Spoken reply volume (0 to 100)", "kind": "int", "min": 0, "max": 100, "restart": False},
    {"key": "speech.rate", "label": "Speaking speed (-10 slow to 10 fast)", "kind": "int", "min": -10, "max": 10, "restart": False},
    {"key": "phone.keep_days", "label": "Keep phone messages for this many days", "kind": "int", "min": 1, "max": 90, "restart": False},
    {"key": "general.dry_run", "label": "Practice mode", "kind": "bool", "restart": False,
     "help": "Work out suggestions as usual, but send nothing to anyone's phone. They show up here as \"would have sent\"."},
    {"key": "shopping.predict", "label": "Suggest restocking things you buy regularly", "kind": "bool", "restart": False},
    {"key": "briefing.enabled", "label": "Morning message", "kind": "bool", "restart": False,
     "help": "One short message: today's plans, what needs using up, and your grocery list. It counts toward the daily limit."},
    {"key": "briefing.time", "label": "Send the morning message at", "kind": "text", "restart": False, "pattern": r"\d\d:\d\d"},
    {"key": "digest.enabled", "label": "Weekly summary, Sunday evening", "kind": "bool", "restart": False},
    {"key": "fridge.estimate_shelf_life", "label": "Guess a use-by date when none is printed", "kind": "bool", "restart": False,
     "help": "Counted from the day an item showed up in the fridge. Only a nudge to check it."},
    {"key": "fridge.trust_local_dates", "label": "Trust dates the local model reads", "kind": "bool", "restart": False,
     "help": "Reading small print is hard for local models. Leave this off until it has proven itself."},
    {"key": "commands.confirm", "label": "Confirm voice commands on my phone", "kind": "bool", "restart": False},
    {"key": "ui.household", "label": "Name shown at the top", "kind": "text", "restart": False, "max_len": 40},
]


def _get_path(cfg: dict, key: str):
    t, k = key.split(".")
    return cfg.get(t, {}).get(k, "")


def settings_get(cfg: dict) -> list[dict]:
    return [{**s, "value": _get_path(cfg, s["key"])} for s in SETTINGS]


def settings_set(cfg: dict, updates: dict) -> dict:
    meta = {s["key"]: s for s in SETTINGS}
    restart = False
    for key, val in updates.items():
        m = meta.get(key)
        if m is None:
            raise ApiError(f"'{key}' can't be changed here")
        if m["kind"] == "int":
            try:
                val = int(val)
            except (TypeError, ValueError):
                raise ApiError(f"{m['label']}: enter a whole number") from None
            if not m["min"] <= val <= m["max"]:
                raise ApiError(f"{m['label']}: choose between {m['min']} and {m['max']}")
        elif m["kind"] == "choice":
            if val not in m["options"]:
                raise ApiError(f"{m['label']}: not a valid choice")
        elif m["kind"] == "bool":
            val = bool(val)
        else:
            val = str(val).strip()
            if m.get("pattern") and not re.fullmatch(m["pattern"], val):
                raise ApiError(f"{m['label']}: use the form 06:00-22:00")
            if m.get("pattern"):
                try:
                    C.in_window(val)
                except ValueError:
                    raise ApiError(f"{m['label']}: those aren't real times. Use 00:00 to 23:59") from None
            if len(val) > m.get("max_len", 40):
                raise ApiError(f"{m['label']}: too long")
        table, k = key.split(".")
        C.set_local(table, k, val)
        restart = restart or m["restart"]
    return {"saved": list(updates), "restart_needed": restart}


# ------------------------------------------------------------------------------------------ pause, activity, privacy
def pause(cfg: dict, minutes: int | None) -> dict:
    until = time.time() + int(minutes) * 60 if minutes else None
    data_path(cfg, "pause.json").write_text(json.dumps({"until": until}))
    return {"paused_until": until or "indefinite"}


def resume(cfg: dict) -> dict:
    data_path(cfg, "pause.json").unlink(missing_ok=True)
    return {"ok": True}


def activity(cfg: dict, con, limit: int = 120) -> list[dict]:
    items = []
    names = {"listen": None, "capture_start": "Listener started", "capture_end": "Listener stopped",
             "tv_on": "TV turned on", "tv_off": "TV turned off", "guest": "Guests detected, listening paused",
             "command": None}
    for r in con.execute("SELECT ts,kind,detail FROM events WHERE ts<=? ORDER BY ts DESC LIMIT ?", (time.time(), limit)):
        k, d = r["kind"], r["detail"]
        if k == "listen":
            text = {"on": "Started listening", "paused": "Paused by you", "hours": "Outside listening hours, stopped"}.get(d, d)
        elif k == "command":
            text = d
        else:
            text = names.get(k, k) + (" (muted)" if d == "muted" else "")
        items.append({"t": r["ts"], "kind": "command" if k == "command" else "system", "text": text})
    for r in con.execute("SELECT created,title,status,kind FROM suggestions ORDER BY created DESC LIMIT ?", (limit,)):
        if r["status"] != "held":
            items.append({"t": r["created"], "kind": "suggestion", "text": r["title"], "sub": r["status"]})
    items.sort(key=lambda x: x["t"], reverse=True)
    return items[:limit]


def privacy_delete(cfg: dict, con, what: str, confirm: bool) -> dict:
    if not confirm:
        raise ApiError("confirmation required")
    if what == "transcript":
        n = con.execute("DELETE FROM transcript").rowcount
    elif what == "voices":
        n = con.execute("DELETE FROM voices").rowcount
    elif what == "learning":
        n = con.execute("DELETE FROM training").rowcount
        data_path(cfg, "filter.joblib").unlink(missing_ok=True)
    elif what == "history":
        n = 0
        for tbl in ("suggestions", "mentions", "reminders", "events"):
            n += con.execute(f"DELETE FROM {tbl}").rowcount
    else:
        raise ApiError("unknown data type")
    con.commit()
    return {"deleted": n, "what": what}


def storage(cfg: dict, con) -> dict:
    q = lambda s: con.execute(s).fetchone()["c"]  # noqa: E731
    oldest = con.execute("SELECT MIN(ts) m FROM transcript").fetchone()["m"]
    return {"transcript_rows": q("SELECT COUNT(*) c FROM transcript"), "oldest": oldest,
            "retention_days": cfg["analysis"]["retention_days"], "voices": q("SELECT COUNT(DISTINCT name) c FROM voices"),
            "training": q("SELECT COUNT(*) c FROM training"), "suggestions": q("SELECT COUNT(*) c FROM suggestions"),
            "data_dir": cfg["general"]["data_dir"]}


def restart_listener() -> dict:
    """Windows: restart the scheduled task so new settings apply."""
    import subprocess

    ps = "Stop-ScheduledTask -TaskName 'Kitchen Capture' -ErrorAction SilentlyContinue; " \
         "Start-ScheduledTask -TaskName 'Kitchen Capture'"
    try:
        p = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=30,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as e:
        raise ApiError("Restarting only works on Windows with the scheduled tasks from setup. "
                       "Sign out and in again instead.") from e
    if p.returncode != 0:
        raise ApiError("Could not restart the listener: " + (p.stderr.strip() or "unknown error"))
    return {"ok": True}


# ------------------------------------------------------------------------------------------ Health
def health_get(cfg: dict, con) -> dict:
    """The watchdog's latest check (every 5 minutes), or a fresh quick check if there is none."""
    from .. import health

    if cfg.get("_demo"):
        return _demo_health()
    rep = health.load(cfg)
    if rep is None or time.time() - rep["t"] > 15 * 60:
        rep = health.run(cfg, con, deep=False, from_dashboard=True)
    for r in rep["results"]:  # an older report may say the dashboard was down; it's answering this request
        if r["id"] == "dashboard":
            r.update(status="ok", detail="Running (you're looking at it).", fix="", action="")
    worst = [r["status"] for r in rep["results"]]
    rep["overall"] = "fail" if "fail" in worst else "warn" if "warn" in worst else "ok"
    return rep


def _demo_health() -> dict:
    r = lambda i, n, st, d, f="", a="": {"id": i, "name": n, "status": st, "detail": d, "fix": f, "action": a}  # noqa: E731
    res = [r("python", "Python", "ok", "Python 3.12.8, Kitchen's own copy."),
           r("packages", "Installed parts", "ok", "All 9 parts load."),
           r("storage", "Data folder", "ok", "C:\\Users\\you\\AppData\\Local\\KitchenAssistant (212 GB free)."),
           r("models", "Speech models", "ok", "Downloaded and ready."),
           r("key", "Anthropic API key", "ok", "Saved in Windows Credential Manager."),
           r("listener", "Listening", "ok", "The listener is running and hearing the kitchen."),
           r("analysis", "Suggestion checks", "ok", "Last check 2 hours ago."),
           r("phone", "Phone notifications", "warn", "2 phone(s) paired, but none has checked in for 3 hours.",
             "Open the Kitchen app on your phone. If it says it can't connect, check the address on the Phone page, "
             "and that 'Allow background running' is on."),
           r("dashboard", "Dashboard", "ok", "Running on this computer (port 8765)."),
           r("tasks", "Background tasks", "ok", "All 5 are set up."),
           r("ollama", "Local model (Ollama)", "skip", "Not in use yet. Claude does the thinking for now.")]
    return {"t": time.time() - 120, "deep": False, "overall": "warn", "results": res, "demo": True}


def health_run(cfg: dict, con, deep: bool) -> dict:
    from .. import health

    if cfg.get("_demo"):
        return _demo_health()
    return health.run(cfg, con, deep=deep, from_dashboard=True)


def set_key(cfg: dict, key: str) -> dict:
    key = (key or "").strip()
    if cfg.get("_demo"):
        raise ApiError("This is sample data; nothing is saved.")
    if not key.startswith("sk-") or len(key) < 20 or any(c.isspace() for c in key):
        raise ApiError("That doesn't look like an Anthropic API key. It starts with sk-ant-.")
    from .. import config as C

    try:
        C.set_api_key(key)
    except Exception as e:
        raise ApiError("Couldn't save it to Windows Credential Manager: " + str(e)) from e
    from .. import health

    return health.check_key(cfg, deep=True)


# ------------------------------------------------------------------------------------------ Google
def _g():
    from .. import google

    return google


def google_status(cfg: dict, con) -> dict:
    G = _g()
    acc, pr, last = G.accounts(con), G.prefs(con), G.last_status(con)
    known = sorted({r["name"] for r in con.execute("SELECT DISTINCT name FROM voices")} | set(cfg["people"]) - set(acc))
    return {"client": bool(cfg.get("_demo") or G.get_client()),
            "accounts": [{"name": n, "email": e} for n, e in acc.items()],
            "suggest_names": [n for n in known if n not in acc],
            "lists": {n: {"label": L.LABELS[n], "people": pr["lists"].get(n, [])} for n in L.NAMES},
            "calendar": pr["calendar"], "kinds": KINDS,
            "last": {"ok": last.get("ok", True), "msg": last.get("msg", ""), "person": last.get("person", ""),
                     "t": last.get("t")},
            "pending_events": len(json.loads(C_kv(con, "google_pending_events") or "[]"))}


def C_kv(con, k):
    from ..db import kv_get

    return kv_get(con, k)


def google_client(cfg: dict, client_id: str, secret: str) -> dict:
    try:
        _g().set_client(client_id or "", secret or "")
    except ValueError as e:
        raise ApiError(str(e)) from e
    return {"ok": True}


def google_connect(cfg: dict, name: str, redirect_uri: str) -> dict:
    try:
        name = S.valid_name((name or "").strip())
        return {"url": _g().begin_auth(cfg, name, redirect_uri)}
    except (ValueError, _g().GoogleError) as e:
        raise ApiError(str(e)) from e


def google_disconnect(cfg: dict, con, name: str) -> dict:
    try:
        _g().disconnect(cfg, con, name)
    except _g().GoogleError as e:
        raise ApiError(str(e), 404) from e
    return {"ok": True}


def _g_errors(stats: dict) -> dict:
    errs = stats.get("errors") or []
    return {**{k: v for k, v in stats.items() if k != "errors"},
            "error": (f"{errs[0][0]}: {errs[0][1]}" if errs[0][0] else errs[0][1]) if errs else None}


def google_share(cfg: dict, con, name: str, people: list[str]) -> dict:
    G = _g()
    if name not in L.NAMES:
        raise ApiError("unknown list", 404)
    try:
        return _g_errors(G.set_sharing(cfg, con, name, people or []))
    except G.GoogleError as e:
        raise ApiError(str(e)) from e


def google_sync(cfg: dict, con) -> dict:
    return _g_errors(_g().sync_all(cfg, con))


def google_calendar_prefs(cfg: dict, con, b: dict) -> dict:
    G = _g()
    acc = G.accounts(con)
    pr = G.prefs(con)
    cal = pr["calendar"]
    if "auto" in b:
        cal["auto"] = bool(b["auto"])
    if "kinds" in b:
        cal["kinds"] = [k for k in b["kinds"] if k in KINDS]
    if "owner" in b:
        if b["owner"] not in acc:
            raise ApiError("choose a connected person")
        if b["owner"] != cal["owner"]:
            cal["calendar_id"] = "primary"
        cal["owner"] = b["owner"]
    if "calendar_id" in b:
        cid = str(b["calendar_id"]).strip()
        if not cid or len(cid) > 200:
            raise ApiError("choose a calendar")
        cal["calendar_id"] = cid
    if "invite" in b:
        cal["invite"] = [n for n in b["invite"] if n in acc and n != cal["owner"]]
    if "extra_emails" in b:
        emails = b["extra_emails"] if isinstance(b["extra_emails"], list) else str(b["extra_emails"]).replace(";", ",").split(",")
        emails = [e.strip() for e in emails if e.strip()]
        for e in emails:
            if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", e):
                raise ApiError(f"'{e}' isn't an email address")
        cal["extra_emails"] = emails[:10]
    if "minutes" in b:
        if int(b["minutes"]) not in (15, 30, 45, 60, 90, 120, 180):
            raise ApiError("choose a length from the list")
        cal["minutes"] = int(b["minutes"])
    G.save_prefs(con, pr)
    return cal


def google_calendars(cfg: dict, con) -> list[dict]:
    G = _g()
    try:
        return G.calendars(cfg, con)
    except G.GoogleError as e:
        raise ApiError(str(e), 502) from e


def google_event_add(cfg: dict, con, sid: int, when: str | None) -> dict:
    G = _g()
    s = con.execute("SELECT * FROM suggestions WHERE id=?", (sid,)).fetchone()
    if not s:
        raise ApiError("no such suggestion", 404)
    if s["status"] != "accepted":
        raise ApiError("add it to your lists first, then it can go on the calendar")
    if when and not re.fullmatch(r"\d{4}-\d\d-\d\d(T\d\d:\d\d)?", when):
        raise ApiError("choose a date and time")
    try:
        ev = G.create_event(cfg, con, s, when or None)
    except G.GoogleError as e:
        raise ApiError(str(e)) from e
    return {"link": ev.get("link")}


# ------------------------------------------------------------------------------------------ Fridge
def _F():
    from .. import fridge

    return fridge


def hook_key(cfg: dict) -> str:
    import secrets

    p = data_path(cfg, "fridge_hook_key")
    if p.exists() and len(p.read_text().strip()) >= 24:
        return p.read_text().strip()
    k = secrets.token_urlsafe(24)
    p.write_text(k)
    return k


def fridge_status(cfg: dict, con, now: float | None = None) -> dict:
    F = _F()
    now = now if now is not None else time.time()
    f = cfg["fridge"]
    avg, n = F.rolling_agreement(con, cfg)
    ready = n >= f["graduate_min_audits"] and avg is not None and avg >= f["graduate_agreement"]
    reader = f["backend"] if f["backend"] != "auto" else ("ollama" if ready else "claude")
    items = []
    for r in con.execute("SELECT * FROM fridge_items ORDER BY ignored, seen DESC"):
        days = None
        if r["expires"]:
            days = (dt.date.fromisoformat(r["expires"]) - dt.date.fromtimestamp(now)).days
        items.append({"item": r["item"], "label": r["label"], "level": r["level"], "count": r["count"], "conf": r["conf"],
                      "seen": r["seen"], "expires": r["expires"], "days_left": days,
                      "est_expires": None if r["expires"] else r["est_expires"], "added": r["added"],
                      "est_days_left": None if r["expires"] or not r["est_expires"] else
                      (dt.date.fromisoformat(r["est_expires"]) - dt.date.fromtimestamp(now)).days, "ignored": bool(r["ignored"]),
                      "user_set": bool(r["user_set"]), "snoozed": r["snooze_until"] > now})
    scans = [dict(r) for r in con.execute("SELECT ts,camera,backend,n_items,audited,agreement,note FROM fridge_scans "
                                          "ORDER BY ts DESC LIMIT 10")]
    fixes = con.execute("SELECT COUNT(*) c FROM fridge_fix").fetchone()["c"]
    total = con.execute("SELECT COUNT(*) c FROM fridge_scans").fetchone()["c"]
    return {"enabled": f["enabled"], "cameras": [{"name": c["name"], "type": c["type"], "where": _describe(c)} for c in f["cameras"]],
            "camera_types": sorted(F.CAMERA_TYPES), "items": items, "scans": scans, "total_scans": total,
            "brain": {"mode": f["backend"], "reader": reader, "agreement": avg, "audits": n, "needed": f["graduate_min_audits"],
                      "threshold": f["graduate_agreement"], "corrections": fixes, "model": f["ollama_model"],
                      "trust_local_dates": f["trust_local_dates"]},
            "hook": {"path": "/hook/fridge?key=" + hook_key(cfg), "port": cfg["ui"]["port"], "settle_s": f["settle_s"],
                     "gap_min": f["min_scan_gap_min"]},
            "expiry_days": f["expiry_notify_days"]}


def fridge_enable(cfg: dict, enabled: bool) -> dict:
    if enabled and not cfg["fridge"]["cameras"]:
        raise ApiError("Add a camera first.")
    C.set_local("fridge", "enabled", bool(enabled))
    return {"enabled": bool(enabled)}


def fridge_camera_add(cfg: dict, src: dict) -> dict:
    F = _F()
    try:
        cam = F.validate_camera(_clean_src(src))
        if any(c["name"].lower() == cam["name"].lower() for c in cfg["fridge"]["cameras"]):
            raise ValueError("a camera with that name already exists")
        C.append_block("fridge.cameras", cam)
    except ValueError as e:
        raise ApiError(str(e)) from e
    return {"name": cam["name"]}


def _camera(cfg: dict, name: str | None) -> dict:
    cams = cfg["fridge"]["cameras"]
    cam = next((c for c in cams if c["name"] == name), None) if name else (cams[0] if cams else None)
    if cam is None:
        raise ApiError("no such camera", 404)
    return cam


def fridge_preview(cfg: dict, name: str | None) -> dict:
    """Show the camera's view once, so it can be pointed at the right shelf. Nothing is saved."""
    import base64

    F = _F()
    cam = _camera(cfg, name)
    try:
        img = F.grab(cfg, cam)
    except F.CameraError as e:
        raise ApiError(str(e), 502) from e
    return {"image": f"data:{F.mime(img)};base64," + base64.b64encode(img).decode()}


def fridge_scan(cfg: dict, con, name: str | None) -> dict:
    from ..notify import Notifier

    F = _F()
    cam = _camera(cfg, name)
    r = F.scan(cfg, con, cam["name"], force=True)
    if not r["ok"]:
        raise ApiError(r["reason"], 502)
    sent = F.suggest_all(cfg, con, Notifier(cfg)) if cfg["fridge"]["enabled"] else []
    return {**r, "suggestions": len(sent)}


def fridge_fix(cfg: dict, con, b: dict) -> dict:
    F = _F()
    try:
        F.fix(con, cfg, b.get("item", ""), b.get("level"), b.get("ignore"), expires=b.get("expires"))
    except KeyError:
        raise ApiError("no such item", 404) from None
    except ValueError as e:
        raise ApiError(str(e)) from e
    return {"ok": True}


# ------------------------------------------------------------------------------------------ PIN approvals
def approvals_status(cfg: dict) -> dict:
    from .. import approvals as A

    a = cfg["approvals"]
    prot = [d["name"] for d in cfg["commands"]["devices"] if d.get("protected")]
    demo = bool(cfg.get("_demo"))
    return {"enabled": a["enabled"], "pin_set": demo or A.pin_is_set(), "base_url": a["base_url"], "port": a["port"],
            "expires_s": a["expires_s"], "max_wrong": a["max_wrong"], "lockout_min": a["lockout_min"],
            "protected": prot, "problem": None if demo else A.ready(cfg), "recent": A.recent(cfg, 8)}


def approvals_save(cfg: dict, b: dict) -> dict:
    url = (b.get("base_url") or "").strip()
    if url and not re.match(r"^https?://[A-Za-z0-9.\-_]+(:\d{2,5})?/?$", url):
        raise ApiError("Use an address like http://192.168.1.20:8766 (your computer's address, then the port).")
    C.set_local("approvals", "base_url", url.rstrip("/"))
    if "enabled" in b:
        C.set_local("approvals", "enabled", bool(b["enabled"]))
    return {"ok": True, "restart": "Restart the dashboard for the change to take effect."}


def pin_set(cfg: dict, b: dict) -> dict:
    from .. import approvals as A

    try:
        A.set_pin(b.get("pin", ""), b.get("current"))
    except ValueError as e:
        raise ApiError(str(e)) from e
    return {"ok": True}


# ------------------------------------------------------------------------------------------ shopping, meals, away, backup
def _away_until(con) -> float:
    from .. import away

    return away.until(con)


def spending(con, days: int = 7) -> dict:
    from .. import shopping

    return {"week": shopping.spending(con, None, 7), "month": shopping.spending(con, None, 30)}


def meals_ideas(cfg: dict, con) -> list[dict]:
    from .. import meals

    return meals.ideas(cfg, con)


def meals_add(cfg: dict, con, name: str) -> dict:
    from .. import meals

    try:
        out = meals.add_missing(cfg, con, name or "")
    except KeyError:
        raise ApiError("no such recipe", 404) from None
    if out["added"]:
        _sync_later(cfg, "grocery")
    return out


def away_status(cfg: dict, con) -> dict:
    from .. import away

    return {"active": away.active(con), "until": away.until(con) or None, "eligible": away.eligible(cfg),
            "chosen": cfg["away"]["devices"]}


def away_start(cfg: dict, con, until: str) -> dict:
    from .. import away

    try:
        back = dt.datetime.strptime(until, "%Y-%m-%d").replace(hour=12).timestamp()
    except (TypeError, ValueError):
        raise ApiError("Pick the day you're back.") from None
    if back <= time.time():
        raise ApiError("Pick a day in the future.")
    away.start(cfg, con, back)
    return {"until": back}


def away_stop(cfg: dict, con) -> dict:
    from .. import away

    away.stop(cfg, con)
    return {"ok": True}


def away_devices(cfg: dict, names: list) -> dict:
    from .. import away

    ok = {d["name"] for d in away.eligible(cfg)}
    chosen = [n for n in names if n in ok]
    C.set_local("away", "devices", chosen)
    return {"chosen": chosen}


def briefing_preview(cfg: dict, con) -> dict:
    from .. import briefing

    return {"morning": briefing.build(cfg, con), "week": briefing.digest(cfg, con)}


def backup_info(cfg: dict) -> dict:
    from .. import backup

    last = backup.last_backup(cfg)
    files = sorted((p.name for p in backup.backups_dir(cfg).glob("kitchen-*.zip")), reverse=True)
    return {"last": last, "files": files}


def backup_make(cfg: dict) -> dict:
    from .. import backup

    p = backup.make(cfg)
    backup.prune(cfg)
    return {"name": p.name}


def backup_path(cfg: dict, name: str):
    from .. import backup

    p = backup.backups_dir(cfg) / name
    if not re.match(r"^kitchen-[0-9-]+\.zip$", name) or not p.exists():
        raise ApiError("no such backup", 404)
    return p


# ------------------------------------------------------------------------------------------ spoken replies
def speech_status(cfg: dict) -> dict:
    from .. import speech

    sp = cfg["speech"]
    return {"enabled": sp["enabled"], "suggestions": sp["suggestions"], "voice": sp["voice"], "hours": sp["hours"],
            "voices": speech.voices(), "volume": sp["volume"], "rate": sp["rate"]}


def speech_set(cfg: dict, b: dict) -> dict:
    for k in ("enabled", "suggestions"):
        if k in b:
            C.set_local("speech", k, bool(b[k]))
    return {"ok": True}


def speech_test(cfg: dict) -> dict:
    from .. import speech

    ok = speech.say(cfg, "Hello, this is the kitchen. Can you hear me?", force=True, wait=True)
    return {"ok": ok}


# ------------------------------------------------------------------------------------------ phone app
def _lan_ip() -> str:
    import socket

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sk:
            sk.connect(("10.255.255.255", 1))
            return sk.getsockname()[0]
    except OSError:
        return ""


def phone_status(cfg: dict, con) -> dict:
    from .. import phone as P

    p = cfg["phone"]
    ip = _lan_ip()
    addr = p["url"] or (f"http://{ip}:{p['port']}" if ip else "")
    return {"enabled": p["enabled"], "port": p["port"], "url": p["url"], "address": addr, "delivery": p["delivery"],
            "people": sorted(cfg.get("people", {})), "devices": P.devices(con)}


def phone_save(cfg: dict, b: dict) -> dict:
    url = (b.get("url") or "").strip()
    if url and not re.match(r"^https?://[A-Za-z0-9.\-_]+(:\d{2,5})?/?$", url):
        raise ApiError("Use an address like http://100.101.102.103:8767 (the Tailscale address, then the port).")
    C.set_local("phone", "url", url.rstrip("/"))
    if "enabled" in b:
        C.set_local("phone", "enabled", bool(b["enabled"]))
    if b.get("delivery") in ("auto", "both", "app", "ntfy"):
        C.set_local("phone", "delivery", b["delivery"])
    return {"ok": True, "restart": "Restart the dashboard for the change to take effect."}


def phone_code(cfg: dict, con, person: str) -> dict:
    from .. import phone as P

    if person and person not in cfg.get("people", {}):
        raise ApiError("Unknown person.")
    return {"ok": True, **P.new_code(con, person)}


def phone_remove(cfg: dict, con, did: str) -> dict:
    from .. import phone as P

    return {"ok": P.remove_device(con, did)}
