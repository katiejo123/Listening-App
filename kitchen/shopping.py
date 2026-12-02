"""What you buy, what it costs, and when you're about to run out. All from ticking items off the grocery list."""
from __future__ import annotations

import json
import statistics
import time

from . import config as C
from . import lists as L
from .analyze import _budget, _send

MIN_BUYS = 3  # need a few purchases before guessing a rhythm


def set_price(con, item: str, store: str, price: float, now: float | None = None) -> None:
    try:
        price = round(float(price), 2)
    except (TypeError, ValueError):
        raise ValueError("a price is a number, like 4.99") from None
    if not 0 < price < 10000:
        raise ValueError("a price is a number, like 4.99")
    now = now if now is not None else time.time()
    con.execute("INSERT INTO prices(item,store,price,ts) VALUES(?,?,?,?) ON CONFLICT(item,store) DO UPDATE SET price=excluded.price, ts=excluded.ts",
                (L.norm_text(item), L.norm_store(store or ""), price, now))
    con.commit()


def clear_price(con, item: str, store: str) -> None:
    con.execute("DELETE FROM prices WHERE item=? AND store=?", (L.norm_text(item), L.norm_store(store or "")))
    con.commit()


def price_of(con, item: str, store: str) -> float | None:
    k, s = L.norm_text(item), L.norm_store(store or "")
    r = con.execute("SELECT price FROM prices WHERE item=? AND store=?", (k, s)).fetchone()
    if r is None and s == "":  # no store given: any known price for this item
        r = con.execute("SELECT price FROM prices WHERE item=? ORDER BY ts DESC LIMIT 1", (k,)).fetchone()
    return r["price"] if r else None


def spending(con, now: float | None = None, days: int = 7) -> dict:
    """Rough spend from ticked-off items with a known price. Items with no price are counted, not guessed."""
    now = now if now is not None else time.time()
    rows = con.execute("SELECT item,label,store FROM purchases WHERE ts>=?", (now - days * 86400,)).fetchall()
    by, unpriced, total = {}, 0, 0.0
    for r in rows:
        p = price_of(con, r["item"], r["store"])
        name = r["store"] or "No store"
        e = by.setdefault(name, {"store": name, "total": 0.0, "items": 0})
        e["items"] += 1
        if p is None:
            unpriced += 1
        else:
            e["total"] += p
            total += p
    return {"days": days, "total": round(total, 2), "items": len(rows), "unpriced": unpriced,
            "by_store": sorted(({**e, "total": round(e["total"], 2)} for e in by.values()), key=lambda e: -e["total"])}


def rhythm(con, item: str, now: float):
    """(typical days between purchases, days since the last one, label, store), or None if there isn't a pattern yet."""
    rows = con.execute("SELECT ts,label,store FROM purchases WHERE item=? ORDER BY ts", (item,)).fetchall()
    days = []
    for r in rows:  # several ticks on one shopping day count once
        d = int(r["ts"] // 86400)
        if not days or days[-1][0] != d:
            days.append((d, r))
    if len(days) < MIN_BUYS:
        return None
    gaps = [b[0] - a[0] for a, b in zip(days, days[1:]) if b[0] - a[0] >= 1]
    if len(gaps) < MIN_BUYS - 1:
        return None
    typical = statistics.median(gaps)
    spread = max(gaps) - min(gaps)
    if typical < 2 or spread > typical:  # too irregular to predict
        return None
    last = days[-1][1]
    return typical, (now - last["ts"]) / 86400, last["label"], last["store"]


def suggest_restock(cfg: dict, con, notifier, now: float | None = None) -> list[int]:
    """'You usually buy eggs about every 9 days, and it's been 9.' Same daily cap as everything else."""
    now = now if now is not None else time.time()
    if not cfg.get("shopping", {}).get("predict", True):
        return []
    budget = _budget(con, cfg, now)
    if budget <= 0:
        return []
    on_list = {L.norm_text(i["text"]) for i in L.read(cfg, "grocery") if not i["done"]}
    fridge_ok = {r["item"] for r in con.execute("SELECT item FROM fridge_items WHERE ignored=0 AND level IN ('full','half')")}
    sent = []
    cands = []
    for (item,) in con.execute("SELECT DISTINCT item FROM purchases").fetchall():
        if item in on_list or item in fridge_ok:
            continue
        r = rhythm(con, item, now)
        if r is None:
            continue
        typical, since, label, store = r
        if since < typical * 0.9 or since > typical * 3:
            continue
        cands.append((since / typical, item, typical, since, label, store))
    for ratio, item, typical, since, label, store in sorted(cands, reverse=True):
        if budget <= 0:
            break
        key = f"grocery:{item}" + (f" @{L.norm_store(store)}" if store else "")
        if con.execute("SELECT 1 FROM suggestions WHERE key=? AND created>=?", (key, now - 14 * 86400)).fetchone():
            continue  # asked recently, whatever the answer was
        title = f"Restock {label.lower()}?"
        body = f"You buy it about every {typical:g} days, and the last time was {int(since)} days ago."
        cur = con.execute("INSERT INTO suggestions(created,day,kind,key,title,body,priority,status,source,meta) "
                          "VALUES(?,?,'grocery',?,?,?,3,'held','prediction',?)",
                          (now, C.day_of(now), key, title, body, json.dumps({"item": label, "store": store})))
        con.commit()
        if _send(con, notifier, cur.lastrowid):
            sent.append(cur.lastrowid)
            budget -= 1
    return sent
