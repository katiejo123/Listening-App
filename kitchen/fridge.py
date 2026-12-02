"""Fridge camera: read a photo, keep only the list of what's in it and how much is left, throw the photo away.

* Claude reads every photo until the local vision model's readings match Claude's closely enough (the same
  "graduation" idea as the conversation analysis); then the local model reads them and Claude only spot-checks.
* While Claude is the reader, the local model also reads the same photo in the background so there is a running
  measure of how close it is. Corrections you make on the dashboard are kept as ground truth.
* The local model cannot be re-trained here. It improves through the household-specific hints in its prompt (the
  items it has seen and the mistakes you corrected). If it never gets close enough, Claude simply stays the reader.
"""
from __future__ import annotations

import base64
import json
import logging
import random
import subprocess
import time
import urllib.parse
import urllib.request

from . import config as C
from . import lists as L
from .analyze import _budget, _recent_key, _send
from .llm import parse_json

log = logging.getLogger("kitchen.fridge")

LEVELS = ["out", "low", "half", "full"]  # "unknown" is also allowed and is never acted on
ORDER = {n: i for i, n in enumerate(LEVELS)}
CAMERA_TYPES = {"url": ["url"], "homeassistant": ["url", "entity"], "command": ["cmd"]}

SYSTEM = """You look at one photo of the inside of a refrigerator, freezer or pantry and list the food you can clearly \
see and roughly how much of each is left.

Rules:
- Only list items you can clearly identify. Never guess what is hidden behind other things or inside opaque containers.
- level: "full" (plenty), "half", "low" (almost gone, one or two servings, or a nearly empty container) or "out" \
(an empty container you can clearly see, or a shelf spot that is plainly bare). Use "unknown" when you cannot tell \
how much is left, for example an opaque carton. "unknown" is a good answer; do not force a level.
- count: the number of countable units you can see (eggs, apples, cans), otherwise null.
- confidence: 0 to 1, how sure you are of the item AND its level.
- Use short everyday names: "milk", "eggs", "butter", "cheddar", "orange juice".
- expires: a "YYYY-MM-DD" date ONLY when a printed use-by, best-by, sell-by or expiry date is clearly legible in the \
photo for that item. If only a month and year are legible use the last day of that month. Never work out a date from \
how long that kind of food usually lasts. Otherwise null.
- Ignore people, documents, labels and anything that is not food or drink.
- KNOWN ITEMS and CORRECTIONS describe this household's fridge. Use them for consistent names and to avoid repeating \
mistakes they corrected.
Reply with one JSON object only: {"items":[{"item":"eggs","level":"low","count":3,"expires":null,"confidence":0.8}]}"""


# ------------------------------------------------------------------------------------------ cameras
class CameraError(Exception):
    pass


def validate_camera(cam: dict) -> dict:
    t = cam.get("type")
    if t not in CAMERA_TYPES:
        raise ValueError("camera type must be one of: " + ", ".join(CAMERA_TYPES))
    name = L.clean(cam.get("name"), 30)
    if not name:
        raise ValueError("give the camera a name")
    out = {"type": t, "name": name}
    for f in CAMERA_TYPES[t]:
        v = cam.get(f)
        if not v or (isinstance(v, list) and not v):
            raise ValueError(f"a {t} camera needs: {f}")
        out[f] = v
    if t in ("url", "homeassistant") and not str(out["url"]).startswith(("http://", "https://")):
        raise ValueError("the address must start with http:// or https://")
    return out


def grab(cfg: dict, cam: dict) -> bytes:
    """One still image, in memory only. Raises CameraError with a plain-language reason."""
    t, limit = cam["type"], int(cfg["fridge"]["max_image_mb"] * 1024 * 1024)
    try:
        if t in ("url", "homeassistant"):
            url = cam["url"]
            headers = {}
            if t == "homeassistant":
                token = C.get_secret("homeassistant")
                if not token:
                    raise CameraError("no Home Assistant token; run: python -m kitchen setsecret homeassistant")
                url = url.rstrip("/") + "/api/camera_proxy/" + urllib.parse.quote(cam["entity"], safe=".")
                headers["Authorization"] = "Bearer " + token
            else:
                creds = C.get_secret("camera-" + cam["name"].lower())  # optional "user:password"
                if creds:
                    headers["Authorization"] = "Basic " + base64.b64encode(creds.encode()).decode()
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=20) as r:
                data = r.read(limit + 1)
        else:
            p = subprocess.run(cam["cmd"], capture_output=True, timeout=45,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if p.returncode != 0:
                raise CameraError("the camera command failed: " + p.stderr.decode("utf-8", "replace")[-160:].strip())
            data = p.stdout[: limit + 1]
    except CameraError:
        raise
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        raise CameraError(f"couldn't reach the camera: {e}") from e
    if len(data) > limit:
        raise CameraError(f"the photo is bigger than {cfg['fridge']['max_image_mb']} MB; lower the camera's resolution")
    if mime(data) is None:
        raise CameraError("the camera didn't return a JPEG or PNG image")
    return data


def mime(b: bytes) -> str | None:
    if b[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if b[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    return None


# ------------------------------------------------------------------------------------------ the two readers
def _hints(con) -> str:
    known = [r["label"] for r in con.execute("SELECT label FROM fridge_items WHERE ignored=0 ORDER BY seen DESC LIMIT 40")]
    fixes = con.execute("SELECT item,claimed,truth FROM fridge_fix ORDER BY ts DESC LIMIT 12").fetchall()
    ign = [r["label"] for r in con.execute("SELECT label FROM fridge_items WHERE ignored=1 LIMIT 20")]
    import time as _t

    bought = [k for k, v in (_kv(con, "fridge_bought") or {}).items() if _t.time() - v["ts"] < BOUGHT_WINDOW_DAYS * 86400]
    out = "KNOWN ITEMS: " + (", ".join(known) or "(none yet)")
    out += "\nCORRECTIONS: " + ("; ".join(f"{f['item']} was read as {f['claimed']} but was {f['truth']}" for f in fixes) or "(none)")
    if bought:
        out += "\nJUST BOUGHT (probably in here now, but only list what you can actually see): " + ", ".join(bought[:20])
    if ign:
        out += "\nNOT FOOD IN THIS FRIDGE, SKIP: " + ", ".join(ign)
    return out


def call_claude_vision(cfg: dict, system: str, user: str, image: bytes) -> str:
    import anthropic

    key = C.get_api_key()
    if not key:
        raise RuntimeError("No Anthropic API key found. Run: python -m kitchen setkey")
    msg = anthropic.Anthropic(api_key=key).messages.create(
        model=cfg["general"]["model"], max_tokens=1500, system=system,
        messages=[{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": mime(image), "data": base64.b64encode(image).decode()}},
            {"type": "text", "text": user}]}])
    return "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")


def call_ollama_vision(cfg: dict, system: str, user: str, image: bytes) -> str:
    a = cfg["analysis"]
    body = {"model": cfg["fridge"]["ollama_model"], "stream": False, "format": "json", "options": {"temperature": 0.1},
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user, "images": [base64.b64encode(image).decode()]}]}
    req = urllib.request.Request(a["ollama_url"].rstrip("/") + "/api/chat", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=600) as r:
        return json.loads(r.read().decode())["message"]["content"]


def default_vision(cfg: dict):
    def fn(backend: str, system: str, user: str, image: bytes) -> str:
        return (call_claude_vision if backend == "claude" else call_ollama_vision)(cfg, system, user, image)

    return fn


def _date(v, now: float) -> str | None:
    import datetime as dt

    try:
        d = dt.date.fromisoformat(str(v)[:10])
    except (TypeError, ValueError):
        return None
    today = dt.date.fromtimestamp(now)
    return d.isoformat() if -60 <= (d - today).days <= 800 else None  # a misread year is worse than no date


def parse_reading(text: str, now: float | None = None) -> dict[str, dict]:
    """Model output -> {normalised item: {label, level, count, conf}}. Anything malformed is dropped."""
    out: dict[str, dict] = {}
    for it in parse_json(text).get("items", []):
        try:
            label = L.clean(str(it["item"]).lower(), 40)
            level = str(it.get("level", "unknown")).lower()
            if not label:
                continue
            if level not in ORDER:
                level = "unknown"
            conf = max(0.0, min(1.0, float(it.get("confidence", 0.5))))
            count = it.get("count")
            count = int(count) if isinstance(count, (int, float)) and 0 <= count < 500 else None
            out[L.norm_text(label)] = {"label": label, "level": level, "count": count, "conf": conf,
                                       "expires": _date(it.get("expires"), now if now is not None else time.time())}
        except (KeyError, TypeError, ValueError):
            continue
    return out


def agreement(truth: dict[str, dict], other: dict[str, dict]) -> float:
    """How closely `other` matches `truth` (Claude's reading): same level = 1, one step off = 0.5, missing = 0,
    and items `other` invented count against it."""
    ref = {k: v for k, v in truth.items() if v["level"] != "unknown"}
    if not ref:
        return 1.0 if not other else 0.5
    score = 0.0
    for k, v in ref.items():
        o = other.get(k)
        if o is None or o["level"] == "unknown":
            continue
        d = abs(ORDER[o["level"]] - ORDER[v["level"]])
        score += 1.0 if d == 0 else 0.5 if d == 1 else 0.0
    extras = sum(1 for k in other if k not in truth)
    return score / (len(ref) + 0.5 * extras)


# ------------------------------------------------------------------------------------------ who reads the photo
def rolling_agreement(con, cfg: dict) -> tuple[float | None, int]:
    n = cfg["fridge"]["graduate_min_audits"]
    rows = con.execute("SELECT agreement FROM fridge_scans WHERE audited=1 AND agreement IS NOT NULL ORDER BY ts DESC LIMIT ?",
                       (n,)).fetchall()
    return (sum(r["agreement"] for r in rows) / len(rows) if rows else None), len(rows)


def choose_reader(con, cfg: dict, rng: random.Random | None = None) -> tuple[str, bool]:
    """(who reads, whether the other one also reads as a check). Local only takes over once its readings have matched
    Claude's closely, and it hands back to Claude automatically if the match slips."""
    f = cfg["fridge"]
    if f["backend"] == "claude":
        return "claude", False
    if f["backend"] == "ollama":
        return "ollama", False
    rng = rng or random.Random()
    avg, n = rolling_agreement(con, cfg)
    ready = n >= f["graduate_min_audits"] and avg is not None and avg >= f["graduate_agreement"]
    if not ready:
        return "claude", True  # Claude reads; the local model reads too, silently, so we can measure it
    return "ollama", rng.random() < f["audit_rate"]  # local reads; sometimes Claude checks it


# ------------------------------------------------------------------------------------------ scanning
# ------------------------------------------------------------------------------------------ shopping as a clue
BOUGHT_WINDOW_DAYS = 3
SCAN_AFTER_MIN = 45  # give the shopper time to get home and put things away


def _kv(con, k):
    from .db import kv_get

    try:
        return json.loads(kv_get(con, k, "") or "null")
    except ValueError:
        return None


def note_bought(cfg: dict, con, now: float | None = None) -> list[str]:
    """Items ticked off the grocery list since we last looked were probably just bought, so new things are
    probably in the fridge. Works however they were ticked: dashboard, markdown file, or Google Tasks on a phone."""
    from .db import kv_set

    now = now if now is not None else time.time()
    items = [i for i in L.read(cfg, "grocery") if i["done"]]
    info = {L.norm_text(i["text"]): i for i in items}
    done = sorted(info)
    prev = _kv(con, "fridge_done_snapshot")
    bought = _kv(con, "fridge_bought") or {}
    new = []
    if prev is not None:  # the first look is only a baseline, so old ticks don't count as shopping
        for k in done:
            if k and k not in prev:
                bought[k] = {"ts": now, "scanned": False}
                new.append(k)
                con.execute("INSERT INTO purchases(ts,item,label,store) VALUES(?,?,?,?)",
                            (now, k, info[k]["text"], info[k].get("store", "")))
        con.commit()
    bought = {k: v for k, v in bought.items() if now - v["ts"] < BOUGHT_WINDOW_DAYS * 86400}
    kv_set(con, "fridge_done_snapshot", json.dumps(done))
    kv_set(con, "fridge_bought", json.dumps(bought))
    return new


def _bought_ts(con, item: str, now: float) -> float | None:
    for k, v in (_kv(con, "fridge_bought") or {}).items():
        if now - v["ts"] < BOUGHT_WINDOW_DAYS * 86400 and (k == item or k in item.split() or item in k.split()):
            return v["ts"]
    return None


def after_shopping(cfg: dict, con, notifier, now: float | None = None) -> dict:
    """Called every few minutes by `kitchen remind`: once groceries have had time to be put away, take a look."""
    from .db import kv_set

    now = now if now is not None else time.time()
    f = cfg["fridge"]
    note_bought(cfg, con, now)
    if not f["enabled"]:
        return {"ok": False, "reason": "off"}
    bought = _kv(con, "fridge_bought") or {}
    ready = [k for k, v in bought.items() if not v["scanned"] and now - v["ts"] >= SCAN_AFTER_MIN * 60]
    if not ready:
        return {"ok": False, "reason": "nothing new"}
    r = scan(cfg, con, now=now)
    if r["ok"]:
        for k in ready:
            bought[k]["scanned"] = True
        kv_set(con, "fridge_bought", json.dumps(bought))
        r["suggestions"] = len(suggest_all(cfg, con, notifier, now))
    return r


# Rough fridge life in days once it is in the fridge. Deliberately on the cautious side; the date is only a nudge to look.
SHELF = [
    (("milk", "cream", "half and half", "creamer"), 7), (("yogurt", "yoghurt", "kefir"), 14),
    (("cottage cheese", "sour cream", "ricotta"), 10), (("egg",), 28), (("butter",), 60),
    (("cheese",), 21), (("deli", "lunch meat", "ham", "turkey", "bologna"), 5),
    (("chicken", "beef", "pork", "steak", "ground", "sausage", "bacon", "fish", "salmon", "shrimp"), 3),
    (("leftover", "soup", "takeout", "cooked", "pasta sauce"), 4), (("hummus", "guacamole", "salsa", "dip"), 7),
    (("lettuce", "spinach", "salad", "greens", "herb", "cilantro", "basil", "parsley", "mushroom", "berries", "strawberr",
      "raspberr", "blueberr"), 5),
    (("broccoli", "cauliflower", "cucumber", "zucchini", "pepper", "tomato", "grapes", "asparagus", "green bean"), 7),
    (("apple", "carrot", "celery", "cabbage", "orange", "lemon", "lime"), 21), (("juice",), 10), (("tofu",), 7),
    (("tortilla", "bread"), 7),
]


def shelf_days(label: str) -> int | None:
    t = " " + (label or "").lower() + " "
    for words, days in SHELF:
        if any(w in t for w in words):
            return days
    return None


def _est(label: str, added: float) -> str | None:
    import datetime as dt

    d = shelf_days(label)
    return None if d is None else (dt.date.fromtimestamp(added) + dt.timedelta(days=d)).isoformat()


def _store(con, reading: dict[str, dict], cam: str, now: float, estimate: bool = True) -> None:
    # The first ever reading is just "what's already in there": we can't know how old those things are.
    baseline = con.execute("SELECT COUNT(*) c FROM fridge_items").fetchone()["c"] == 0
    for k, r in reading.items():
        old = con.execute("SELECT level, expires FROM fridge_items WHERE item=?", (k,)).fetchone()
        if old is None:
            bt = _bought_ts(con, k, now)
            added = bt if bt else (None if baseline else now)  # ticked off the list = we know when it arrived
            con.execute("INSERT INTO fridge_items(item,label,level,count,conf,seen,camera,expires,expires_conf,added,est_expires) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        (k, r["label"], r["level"], r["count"], r["conf"], now, cam, r.get("expires"), r["conf"] if r.get("expires") else None,
                         added, _est(r["label"], added) if added and estimate else None))
        else:
            exp = r.get("expires")
            restocked = old["level"] in ORDER and r["level"] in ORDER and ORDER[r["level"]] > ORDER[old["level"]]
            if restocked:  # a fresh package: the old date and the old clock no longer apply
                bt = _bought_ts(con, k, now) or now
                con.execute("UPDATE fridge_items SET added=?, est_expires=? WHERE item=?",
                            (bt, _est(r["label"], bt) if estimate else None, k))
            if not exp and restocked:
                exp = None
            elif not exp:
                exp = old["expires"]
            con.execute("UPDATE fridge_items SET prev_level=level, level=?, count=?, conf=?, seen=?, camera=?, user_set=0, "
                        "expires=?, expires_conf=? WHERE item=?",
                        (r["level"], r["count"], r["conf"], now, cam, exp, r["conf"] if exp else None, k))
    con.commit()


def scan(cfg: dict, con, camera: str | None = None, now: float | None = None, vision=None, grabber=None,
         force: bool = False, rng: random.Random | None = None) -> dict:
    """Take one photo and update the inventory. The image never touches the disk."""
    now = now if now is not None else time.time()
    f = cfg["fridge"]
    if not f["enabled"] and not force:
        return {"ok": False, "reason": "The fridge camera is turned off."}
    cams = f["cameras"]
    cam = next((c for c in cams if c["name"] == camera), None) if camera else (cams[0] if cams else None)
    if cam is None:
        return {"ok": False, "reason": "No camera is set up yet."}
    if not force:
        last = con.execute("SELECT MAX(ts) m FROM fridge_scans WHERE camera=?", (cam["name"],)).fetchone()["m"]
        if last and now - last < f["min_scan_gap_min"] * 60:
            return {"ok": False, "reason": "Scanned a moment ago."}
        today = con.execute("SELECT COUNT(*) c FROM fridge_scans WHERE ts>=?", (now - 86400,)).fetchone()["c"]
        if today >= f["max_scans_per_day"]:
            return {"ok": False, "reason": "Today's scan limit is used up."}
    try:
        image = (grabber or grab)(cfg, cam)
    except CameraError as e:
        return {"ok": False, "reason": str(e)}
    vision = vision or default_vision(cfg)
    reader, check = choose_reader(con, cfg, rng)
    trust_dates = lambda who: who == "claude" or f["trust_local_dates"]  # noqa: E731
    other = "ollama" if reader == "claude" else "claude"
    user = _hints(con)
    note, reading, second = "", None, None
    try:
        reading = parse_reading(vision(reader, SYSTEM, user, image), now)
    except Exception as e:  # unreachable model, bad output...
        log.warning("%s could not read the photo: %s", reader, e)
        if f["backend"] != "auto" or reader == "claude":
            del image
            return {"ok": False, "reason": f"The {reader} reader failed: {e}"}
        reader, other, check = "claude", "ollama", False  # local failed: Claude takes it
        try:
            reading = parse_reading(vision("claude", SYSTEM, user, image), now)
            note = "local reader failed; Claude read it"
        except Exception as e2:
            del image
            return {"ok": False, "reason": f"Neither reader could read the photo: {e2}"}
    if check:
        try:
            second = parse_reading(vision(other, SYSTEM, user, image), now)
        except Exception as e:  # a missing local model must never block real readings
            log.info("check reader (%s) unavailable: %s", other, e)
    del image  # nothing else holds the photo
    for who, rd in ((reader, reading), (other, second)):  # dates only from a reader we trust
        if rd is not None and not trust_dates(who):
            for v in rd.values():
                v["expires"] = None
    if second is not None and trust_dates(other) and not trust_dates(reader):
        for k, v in second.items():  # Claude's check fills in dates the local reader isn't trusted with
            if k in reading and v.get("expires"):
                reading[k]["expires"] = v["expires"]
    agree = None
    if second is not None:
        truth, cand = (reading, second) if reader == "claude" else (second, reading)
        agree = agreement(truth, cand)
    cur = con.execute("INSERT INTO fridge_scans(ts,camera,backend,n_items,audited,agreement,note) VALUES(?,?,?,?,?,?,?)",
                      (now, cam["name"], reader, len(reading), int(second is not None), agree, note))
    _store(con, reading, cam["name"], now, f["estimate_shelf_life"])
    return {"ok": True, "scan": cur.lastrowid, "reader": reader, "items": len(reading), "agreement": agree, "note": note}


# ------------------------------------------------------------------------------------------ corrections
def fix(con, cfg: dict, item: str, level: str | None = None, ignore: bool | None = None, now: float | None = None,
        expires: str | None = None) -> None:
    now = now if now is not None else time.time()
    k = L.norm_text(item)
    row = con.execute("SELECT * FROM fridge_items WHERE item=?", (k,)).fetchone()
    if row is None:
        raise KeyError(item)
    if ignore is not None:
        con.execute("UPDATE fridge_items SET ignored=? WHERE item=?", (int(ignore), k))
    if expires is not None:  # "" clears it
        d = _date(expires, now) if expires else None
        if expires and d is None:
            raise ValueError("that date doesn't look right")
        con.execute("UPDATE fridge_items SET expires=?, expires_conf=? WHERE item=?", (d, 1.0 if d else None, k))
    if level is not None:
        if level not in ORDER and level != "unknown":
            raise ValueError("level")
        if level != row["level"]:
            last = con.execute("SELECT backend FROM fridge_scans WHERE camera=? ORDER BY ts DESC LIMIT 1", (row["camera"],)).fetchone()
            con.execute("INSERT INTO fridge_fix(ts,item,claimed,truth,backend) VALUES(?,?,?,?,?)",
                        (now, row["label"], row["level"], level, last["backend"] if last else "claude"))
        con.execute("UPDATE fridge_items SET level=?, user_set=1, conf=1.0, prev_level=level WHERE item=?", (level, k))
    con.commit()


def snooze(con, item: str, days: float, now: float | None = None) -> None:
    now = now if now is not None else time.time()
    con.execute("UPDATE fridge_items SET snooze_until=? WHERE item=?", (now + days * 86400, L.norm_text(item)))
    con.commit()


# ------------------------------------------------------------------------------------------ suggestions
def suggest_low(cfg: dict, con, notifier, now: float | None = None) -> list[int]:
    """Turn running-low readings into grocery suggestions, within the same daily cap as everything else."""
    now = now if now is not None else time.time()
    f = cfg["fridge"]
    if not f["suggest"]:
        return []
    budget = _budget(con, cfg, now)
    if budget <= 0:
        return []
    needed = {L.norm_text(i["text"]) for i in L.read(cfg, "grocery") if not i["done"]}
    rows = con.execute("SELECT * FROM fridge_items WHERE ignored=0 AND snooze_until<=? AND level IN ('low','out') AND conf>=? "
                       "AND seen>=? ORDER BY (level='out') DESC, conf DESC", (now, f["min_confidence"], now - 2 * 86400)).fetchall()
    sent = []
    for r in rows:
        if budget <= 0:
            break
        # a single "low" can be a bad angle; wait for a second look unless the reading is "out" or you set it yourself
        if r["level"] == "low" and r["prev_level"] not in ("low", "out") and not r["user_set"]:
            continue
        if r["item"] in needed:
            continue
        store = L.recall_store(con, r["label"])
        key = f"grocery:{r['item']}" + (f" @{L.norm_store(store)}" if store else "")
        if _recent_key(con, key, "grocery", now, 7):
            continue
        out = r["level"] == "out"
        title = (f"Out of {r['label']}" if out else f"Running low on {r['label']}") + (f" ({store})" if store else "")
        body = "The fridge camera " + ("didn't see any." if out else f"saw about {r['count']} left." if r["count"] else "saw very little left.")
        meta = {"item": r["label"], **({"store": store} if store else {}), "fridge": True}
        cur = con.execute("INSERT INTO suggestions(created,day,kind,key,title,body,priority,status,source,meta) "
                          "VALUES(?,?,'grocery',?,?,?,?,'held','fridge',?)",
                          (now, C.day_of(now), key, title, body, 4 if out else 3, json.dumps(meta)))
        con.commit()
        if _send(con, notifier, cur.lastrowid):
            sent.append(cur.lastrowid)
            budget -= 1
    return sent


def _day_name(d, today) -> str:
    n = (d - today).days
    return "today" if n == 0 else "tomorrow" if n == 1 else d.strftime("on %A") if 1 < n < 7 else d.strftime("on %b %d").replace(" 0", " ")


def suggest_expiring(cfg: dict, con, notifier, now: float | None = None) -> list[int]:
    """'Milk expires tomorrow': a nudge to use it up. Lower priority than running out, same daily cap."""
    import datetime as dt

    now = now if now is not None else time.time()
    f = cfg["fridge"]
    days = int(f["expiry_notify_days"])
    if not f["suggest"] or days <= 0:
        return []
    budget = _budget(con, cfg, now)
    today = dt.date.fromtimestamp(now)
    sent = []
    rows = con.execute("SELECT * FROM fridge_items WHERE ignored=0 AND snooze_until<=? AND seen>=? "
                       "AND level NOT IN ('out','unknown')", (now, now - 3 * 86400)).fetchall()
    due = []
    for r in rows:
        if r["expires"] and (r["expires_conf"] or 0) >= f["min_confidence"]:
            due.append((r["expires"], r, True))
        elif f["estimate_shelf_life"] and r["est_expires"] and not r["expires"]:
            due.append((r["est_expires"], r, False))
    for when, r, printed in sorted(due, key=lambda t: t[0]):
        if budget <= 0:
            break
        d = dt.date.fromisoformat(when)
        left = (d - today).days
        if left > days or left < (-3 if printed else -7):
            continue
        key = f"reminder:{'expiring' if printed else 'check'} {r['item']} {when}"
        if _recent_key(con, key, "reminder", now, 14):
            continue
        name = r["label"].capitalize()
        if printed:
            title = f"{name} " + ("is past its date" if left < 0 else f"expires {_day_name(d, today)}")
            body = "Printed date " + d.strftime("%b %d").replace(" 0", " ") + ". Use it up, or check it before you do."
        else:
            added = dt.date.fromtimestamp(r["added"]).strftime("%b %d").replace(" 0", " ")
            title = f"Check the {r['label']}: eat it or toss it?"
            body = (f"Added about {added}. {name} usually keeps around {shelf_days(r['label'])} days, so it may be time. "
                    "This is an estimate, not a printed date.")
        cur = con.execute("INSERT INTO suggestions(created,day,kind,key,title,body,priority,status,source,meta) "
                          "VALUES(?,?,'reminder',?,?,?,2,'held','fridge',?)",
                          (now, C.day_of(now), key, title, body, json.dumps({"item": r["label"], "fridge": True})))
        con.commit()
        if _send(con, notifier, cur.lastrowid):
            sent.append(cur.lastrowid)
            budget -= 1
    return sent


def suggest_all(cfg: dict, con, notifier, now: float | None = None) -> list[int]:
    from . import meals

    return (suggest_low(cfg, con, notifier, now) + suggest_expiring(cfg, con, notifier, now)
            + meals.suggest_use_it_up(cfg, con, notifier, now))


def after_feedback(con, s, action: str) -> None:
    """A skipped or 'wrong' fridge suggestion pauses that item for a while, so it doesn't nag."""
    if s["source"] != "fridge" or action not in ("dismiss", "wrong"):
        return
    try:
        item = json.loads(s["meta"] or "{}").get("item")
    except ValueError:
        return
    if item:
        snooze(con, item, 14 if action == "wrong" else 7)
        if action == "wrong":
            row = con.execute("SELECT level, camera FROM fridge_items WHERE item=?", (L.norm_text(item),)).fetchone()
            if row:
                con.execute("INSERT INTO fridge_fix(ts,item,claimed,truth,backend) VALUES(?,?,?,'full','claude')",
                            (time.time(), item, row["level"]))
                con.commit()
