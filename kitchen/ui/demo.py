"""Sample data so the dashboard can be previewed (and screenshotted) without a microphone or any real household data."""
from __future__ import annotations

import datetime as dt
import json
import os
import random
import tempfile
import time

import numpy as np

from .. import config as C
from .. import speakers as S
from ..db import connect

WRITE_BLOCKED = {"settings", "wake", "tv", "device", "enroll", "forget", "privacy-delete", "restart", "train", "pause", "resume"}


def seed(now: float | None = None) -> str:
    now = now if now is not None else time.time()
    d = tempfile.mkdtemp(prefix="kitchen-demo-")
    os.environ["KITCHEN_DATA_DIR"] = d
    cfg = C.load()
    con = connect(cfg)
    rng = random.Random(7)
    today = dt.datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    H = 3600

    def ev(ts, kind, detail=""):
        con.execute("INSERT INTO events(ts,kind,detail) VALUES(?,?,?)", (ts, kind, detail))

    for back in range(3, -1, -1):
        base = today - back * 86400
        ev(base + 5.9 * H, "capture_start")
        ev(base + 6 * H, "listen", "on")
        if back:
            ev(base + 22 * H, "listen", "hours")
            ev(base + 22.01 * H, "capture_end")
    # today's shape, laid out as fractions of the time elapsed since 6 am so it looks right at any hour
    span = max((now - today) / H - 6, 4)

    def T(x):
        return today + (6 + x * span) * H

    ev(T(0.22), "listen", "paused")
    ev(T(0.27), "listen", "on")
    for a, b in [(0.08, 0.16), (0.50, 0.58), (0.78, 0.97)]:
        ev(T(a), "tv_on")
        ev(T(b), "tv_off")
    ev(T(0.64), "guest", str(T(0.70)))
    ev(T(0.66), "guest", str(T(0.73)))
    ev(T(0.80), "command", "TV on, asked by Sam")
    ev(T(0.90), "command", "Kitchen lights off, asked by Alex")
    # open session (listener still running now)
    ev(today + 5.9 * H, "capture_start")
    con.commit()

    def sug(hours_ago, kind, title, body, status, due=None, source="claude", day_back=0):
        ts = now - hours_ago * H
        con.execute("INSERT INTO suggestions(created,day,kind,key,title,body,due,status,source) VALUES(?,?,?,?,?,?,?,?,?)",
                    (ts, C.day_of(ts), kind, f"{kind}:{title.lower()[:24]}", title, body, due, status, source))

    sug(1.5, "grocery", "Out of coffee filters", "Mentioned at breakfast. Added to groceries if you accept.", "sent")
    sug(4.0, "event", "Tickets for the Riverside Jazz Night", "You both said you'd love to go. On sale this Friday.", "sent")
    sug(5.5, "habit", "Keep the dentist card by the keys", "The appointment came up four times this month without anyone booking it.", "held")
    sug(26, "gift", "Hiking boots for Alex", "Alex mentioned the old pair is falling apart.", "accepted")
    sug(27, "reminder", "Call the plumber about the drip", "Due tomorrow morning.", "accepted", due="2026-12-03T09:00")
    sug(49, "grocery", "Oat milk and eggs", "Both were mentioned as running low.", "accepted")
    sug(51, "appointment", "Book the vet for Pepper", "Annual shots are due this month.", "dismissed")
    sug(74, "habit", "Put the recycling out Sunday night", "Forgotten three weeks in a row.", "accepted")
    sug(98, "grocery", "Birthday candles", "", "wrong", source="local")
    sug(120, "gift", "A cookbook for Mom", "Her birthday is in January.", "accepted", source="local")
    sug(160, "event", "Farmers market opening day", "", "dismissed", source="local")
    for i in range(10):
        sug(170 + i * 20, rng.choice(["grocery", "gift", "reminder", "event"]), f"Earlier idea {i}", "", rng.choice(["accepted", "accepted", "dismissed"]), source="claude")
    for k in ("trash day", "dentist"):
        for b in (1, 3, 6, 8):
            con.execute("INSERT OR IGNORE INTO mentions(key,day) VALUES(?,?)", (k, C.day_of(now - b * 86400)))
    for i in range(46):
        con.execute("INSERT INTO training(created,embedding,label,weight,source) VALUES(?,?,?,?,?)",
                    (now - i * 3 * H, np.zeros(4, dtype=np.float32).tobytes(), 1 if i % 3 else 0, 1.0, "claude"))
    for i in range(30):
        ts = now - rng.random() * 3 * 86400
        con.execute("INSERT INTO transcript(ts,text,speaker) VALUES(?,?,?)", (ts, "demo", rng.choice(["Sam", "Alex"])))
    # two enrolled voices that are well separated
    g = np.random.default_rng(3)
    for name in ("Sam", "Alex"):
        centre = g.normal(size=256)
        centre /= np.linalg.norm(centre)
        embs = []
        for _ in range(14):
            v = centre + g.normal(size=256) * 0.03
            embs.append(v / np.linalg.norm(v))
        S.add_voice(con, name, embs, now - 20 * 86400)
    from ..db import kv_set
    from .. import lists as L0

    for it_, st_, ai_ in [("chips", "Costco", "3"), ("chips", "Trader Joe's", ""), ("paper towels", "Costco", "14")]:
        L0.remember(con, it_, st_, ai_, now)
    con.execute("INSERT INTO suggestions(created,day,kind,key,title,body,status,source,meta) VALUES(?,?,?,?,?,?,?,?,?)",
                (now - 0.8 * H, C.day_of(now), "grocery", "grocery:recipe baked potato soup", "Make baked potato soup",
                 "Add 4 to your grocery list: Russet potatoes, Cheddar, Bacon, Chives", "sent", "claude", "{}"))

    kv_set(con, "google_accounts", json.dumps({"Sam": "sam.parker@gmail.com", "Alex": "alex.parker@gmail.com"}))
    kv_set(con, "google_prefs", json.dumps({"lists": {"grocery": ["Sam", "Alex"], "gifts": ["Sam"]},
        "calendar": {"auto": True, "kinds": ["event", "appointment", "reminder"], "calendar_id": "fam@group", "owner": "Sam",
                     "invite": ["Alex"], "extra_emails": [], "minutes": 60}}))
    kv_set(con, "google_status", json.dumps({"t": now - 600, "ok": True, "msg": "", "person": ""}))
    row = con.execute("SELECT id FROM suggestions WHERE title LIKE 'Call the plumber%'").fetchone()
    con.execute("INSERT INTO gevents(suggestion_id,event_id,calendar_id,owner,link,created) VALUES(?,?,?,?,?,?)",
                (row["id"], "ev1", "fam@group", "Sam", "https://calendar.google.com/", now - 26 * H))
    con.commit()
    for i, (what, who, st, note) in enumerate([("unlock", "Sam", "approved", "Done: front door unlocked."), ("open", "Alex", "denied", ""),
                                               ("unlock", "", "expired", "")]):
        con.execute("INSERT INTO approvals(id,ts,device,action,who,expires,status,note) VALUES(?,?,?,?,?,?,?,?)",
                    (f"demo{i}", now - (i * 26 + 5) * 3600, "front door" if what == "unlock" else "garage", what, who, now, st, note))
    for i, (nm, who, seen) in enumerate([("Sam's Pixel", "Sam", 0.1), ("Alex's phone", "Alex", 7)]):
        con.execute("INSERT INTO devices(id,name,person,token_hash,created,last_seen) VALUES(?,?,?,?,?,?)",
                    (f"demo{i}", nm, who, f"demo-hash-{i}", now - 20 * 86400, now - seen * 3600))
    for i, (item, label, store, price, ago) in enumerate([("chip", "Chips", "Costco", 6.49, 1), ("egg", "Eggs", "Costco", 8.99, 2), ("milk", "Milk", "Trader Joe's", 3.99, 3),
                                                          ("bread", "Bread", "Trader Joe's", 3.49, 3), ("yogurt", "Yogurt", "", None, 5), ("coffee", "Coffee", "Costco", 14.99, 6),
                                                          ("milk", "Milk", "Trader Joe's", 3.99, 12), ("egg", "Eggs", "Costco", 8.99, 11)]):
        con.execute("INSERT INTO purchases(ts,item,label,store) VALUES(?,?,?,?)", (now - ago * 86400, item, label, store))
        if price:
            from .. import shopping

            shopping.set_price(con, item, store, price, now)
    # fridge: a few items, one with a printed date, some with estimated ones
    import datetime as _dt
    D = lambda n: (_dt.date.fromtimestamp(now) + _dt.timedelta(days=n)).isoformat()  # noqa: E731
    for item, label, level, cnt, exp, est, added in [
        ("milk", "milk", "low", None, D(2), None, now - 5 * 86400), ("yogurt", "yogurt", "half", 4, None, D(1), now - 13 * 86400),
        ("chicken breast", "chicken breast", "full", None, None, D(3), now - 1 * 86400), ("egg", "eggs", "half", 6, None, D(20), now - 8 * 86400),
        ("cheddar", "cheddar", "full", None, D(40), None, None), ("butter", "butter", "low", None, None, None, None),
        ("orange juice", "orange juice", "out", None, None, None, None), ("spinach", "spinach", "full", None, None, D(2), now - 3 * 86400)]:
        con.execute("INSERT INTO fridge_items(item,label,level,count,conf,seen,camera,expires,expires_conf,added,est_expires) "
                    "VALUES(?,?,?,?,0.9,?,'Main fridge',?,?,?,?)", (item, label, level, cnt, now - 2 * 3600, exp, 0.9 if exp else None, added, est))
    for i, (b, n, ag) in enumerate([("claude", 7, 0.82), ("claude", 6, 0.78), ("claude", 8, 0.9), ("ollama", 7, None), ("claude", 7, 0.86)]):
        con.execute("INSERT INTO fridge_scans(ts,camera,backend,n_items,audited,agreement,note) VALUES(?,?,?,?,?,?,?)",
                    (now - (i + 1) * 9 * 3600, "Main fridge", b, n, 1 if ag is not None else 0, ag, ""))
    con.commit()
    con.close()
    lists = {"grocery.md": ["- [ ] Chips {Costco | 3} (2026-12-02)", "- [ ] Chips {Trader Joe's | } (2026-12-02)",
                            "- [ ] Paper towels {Costco | 14} (2026-12-01)", "- [ ] Rotisserie chicken {Costco | Deli} (2026-12-02)",
                            "- [ ] Frozen dumplings {Trader Joe's | Freezer} (2026-12-01)", "- [ ] Everything bagel seasoning {Trader Joe's | 4} (2026-11-30)",
                            "- [ ] Coffee filters {Target | 9} (2026-12-02)", "- [ ] Oat milk (2026-11-30)", "- [ ] Eggs (2026-11-30)",
                            "- [x] Lemons {Trader Joe's | Produce} (2026-11-28)", "- [x] Dish soap {Target | 12} (2026-11-27)"],
             "gifts.md": ["- [ ] Hiking boots for Alex (2026-12-01)", "- [ ] A cookbook for Mom (2026-11-27)"],
             "events.md": ["- [ ] Riverside Jazz Night, Friday (2026-12-02)"],
             "reminders.md": ["- [ ] Call the plumber about the drip (2026-12-01)"],
             "habits.md": ["- [ ] Put the recycling out Sunday night (2026-11-29)"]}
    (C.data_path(cfg, "lists")).mkdir(exist_ok=True)
    for n, lines in lists.items():
        C.data_path(cfg, "lists", n).write_text("\n".join(lines) + "\n", encoding="utf-8")
    import json as _j
    (C.data_path(cfg, "recipes.json")).write_text(_j.dumps([
        {"name": "Baked Potato Soup", "notes": "Serves 6. Bake the potatoes the day before.", "ingredients": [
            {"item": "Russet potatoes", "qty": "4 large", "store": "", "staple": False},
            {"item": "Cheddar", "qty": "2 cups", "store": "Costco", "staple": False},
            {"item": "Bacon", "qty": "6 slices", "store": "", "staple": False},
            {"item": "Chives", "qty": "1 bunch", "store": "", "staple": False},
            {"item": "Butter", "qty": "4 tbsp", "store": "", "staple": True}, {"item": "Salt", "qty": "", "store": "", "staple": True}]},
        {"name": "Sheet Pan Chicken Fajitas", "notes": "", "ingredients": [
            {"item": "Chicken breast", "qty": "2 lb", "store": "Costco", "staple": False},
            {"item": "Bell peppers", "qty": "3", "store": "", "staple": False}, {"item": "Tortillas", "qty": "8", "store": "", "staple": False},
            {"item": "Chips", "qty": "", "store": "Costco", "staple": False}]}]))
    # stamp the heartbeat as alive (refreshed by the loader below)
    return d


def patch(cfg: dict, now: float | None = None) -> dict:
    """Demo household: TVs and devices configured, listener 'alive' right now."""
    from .. import state as ST

    cfg["_demo"] = True
    cfg["ui"]["household"] = "The Parkers' kitchen"
    cfg["tv"]["sources"] = [{"name": "Living room TV", "type": "roku", "host": "192.168.1.40"},
                            {"name": "TV power plug", "type": "shelly", "host": "192.168.1.52"}]
    cfg["commands"].update(enabled=True, wake="hey kitchen", wake_aliases=["hey kitchen please"])
    cfg["commands"]["devices"] = [
        {"name": "kitchen lights", "type": "homeassistant", "entity": "light.kitchen", "aliases": ["lights", "the light"]},
        {"name": "coffee maker", "type": "shelly", "host": "192.168.1.61", "aliases": ["coffee"]},
        {"name": "living room blinds", "type": "homeassistant", "url": "http://homeassistant.local:8123", "entity": "cover.living_room_blinds", "aliases": ["blinds"]},
        {"name": "thermostat", "type": "homeassistant", "url": "http://homeassistant.local:8123", "entity": "climate.hall", "aliases": ["heat"]},
        {"name": "front door", "type": "homeassistant", "url": "http://homeassistant.local:8123", "entity": "lock.front_door", "protected": True},
        {"name": "garage", "type": "homeassistant", "url": "http://homeassistant.local:8123", "entity": "cover.garage", "protected": True}]
    cfg["approvals"].update(enabled=True, base_url="http://192.168.1.20:8766")
    cfg["phone"].update(enabled=True)
    cfg["analysis"]["daily_cap"] = 3
    cfg["fridge"].update(enabled=True, cameras=[{"name": "Main fridge", "type": "url", "url": "http://192.168.1.50/snapshot.jpg"}])
    t = now if now is not None else time.time()
    ST.write_state(cfg, running=True, listening=True, reason="on", tv_on=False, tv_muted=False, guest_until=0,
                   enrolled=["Alex", "Sam"], wake="hey kitchen")
    return cfg
