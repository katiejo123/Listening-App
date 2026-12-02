"""Dinner ideas from your saved recipes, what's in the fridge, and what needs using up. No guessing by a model: it
only compares lists, so it's quick, private and free."""
from __future__ import annotations

import datetime as dt
import json
import time

from . import config as C
from . import lists as L
from . import recipes as R
from .analyze import _budget, _send

SOON_DAYS = 3


def _match(a: str, b: str) -> bool:
    x, y = set(a.split()), set(b.split())
    return bool(x and y) and (x <= y or y <= x)


def fridge_state(con, now: float | None = None) -> dict[str, dict]:
    """item key -> {label, days} for what's in the fridge. days = days to the printed or estimated date, or None."""
    now = now if now is not None else time.time()
    today = dt.date.fromtimestamp(now)
    out = {}
    for r in con.execute("SELECT * FROM fridge_items WHERE ignored=0 AND level NOT IN ('out')"):
        d = r["expires"] or r["est_expires"]
        out[r["item"]] = {"label": r["label"], "days": (dt.date.fromisoformat(d) - today).days if d else None}
    return out


def _split(recipe: dict, fridge: dict, listed: set[str]):
    have, soon, need, on_list = [], [], [], []
    for ing in recipe["ingredients"]:
        if ing.get("staple"):
            continue
        n = L.norm_text(ing["item"])
        hit = next((v for k, v in fridge.items() if _match(n, k)), None)
        if hit:
            have.append(ing["item"])
            if hit["days"] is not None and hit["days"] <= SOON_DAYS:
                soon.append({"item": ing["item"], "label": hit["label"], "days": hit["days"]})
        elif any(_match(n, k) for k in listed):
            on_list.append(ing["item"])
        else:
            need.append(ing)
    return have, soon, need, on_list


def ideas(cfg: dict, con, now: float | None = None, limit: int = 6) -> list[dict]:
    now = now if now is not None else time.time()
    fridge = fridge_state(con, now)
    listed = {L.norm_text(i["text"]) for i in L.read(cfg, "grocery") if not i["done"]}
    out = []
    for r in R.load(cfg):
        total = sum(1 for i in r["ingredients"] if not i.get("staple")) or 1
        have, soon, need, on_list = _split(r, fridge, listed)
        score = len(have) / total + 0.6 * len(soon) - 0.08 * len(need)
        out.append({"name": r["name"], "have": have, "uses_soon": soon, "need": [i["item"] for i in need],
                    "on_list": on_list, "score": round(score, 3), "ready": not need and not on_list})
    out.sort(key=lambda x: -x["score"])
    return out[:limit]


def add_missing(cfg: dict, con, name: str, now: float | None = None) -> dict:
    """Put only what's neither in the fridge nor already on the list onto the grocery list."""
    rec = R.find(cfg, name)
    if not rec:
        raise KeyError(name)
    fridge = fridge_state(con, now)
    listed = {L.norm_text(i["text"]) for i in L.read(cfg, "grocery") if not i["done"]}
    _, _, need, _ = _split(rec, fridge, listed)
    added = []
    for ing in need:
        action, _ = L.add_or_restock(cfg, "grocery", R._line(ing), ing.get("store", ""), con=con, now=now)
        if action != "already":
            added.append(ing["item"])
    return {"added": added}


def suggest_use_it_up(cfg: dict, con, notifier, now: float | None = None) -> list[int]:
    """'Spinach and chicken need using: Sheet Pan Fajitas?' Same daily cap as everything else."""
    now = now if now is not None else time.time()
    budget = _budget(con, cfg, now)
    if budget <= 0:
        return []
    fridge = fridge_state(con, now)
    listed = {L.norm_text(i["text"]) for i in L.read(cfg, "grocery") if not i["done"]}
    best = None
    for r in R.load(cfg):
        have, soon, need, on_list = _split(r, fridge, listed)
        soon = [s for s in soon if s["days"] >= -2]
        if not soon or len(need) > 4:
            continue
        rank = (-len(soon), len(need))
        if best is None or rank < best[0]:
            best = (rank, r, soon, need)
    if best is None:
        return []
    _, rec, soon, need = best
    key = f"reminder:useup {rec['name'].lower()}"
    if con.execute("SELECT 1 FROM suggestions WHERE key=? AND created>=?", (key, now - 7 * 86400)).fetchone():
        return []
    names = [s["label"] for s in soon]
    what = " and ".join(names[:2]) if len(names) <= 2 else ", ".join(names[:2]) + " and more"
    title = f"Use up the {what}: {rec['name']}?"
    body = f"{rec['name']} uses your {what}, which {'needs' if len(names) == 1 else 'need'} eating soon."
    if need:
        body += " You'd need to buy " + ", ".join(i["item"] for i in need) + "."
    meta = {"recipe": {"name": rec["name"], "ingredients": need}} if need else {"recipe_ok": rec["name"]}
    cur = con.execute("INSERT INTO suggestions(created,day,kind,key,title,body,priority,status,source,meta) VALUES(?,?,?,?,?,?,2,'held','meals',?)",
                      (now, C.day_of(now), "grocery" if need else "reminder", key, title, body, json.dumps(meta)))
    con.commit()
    return [cur.lastrowid] if _send(con, notifier, cur.lastrowid) else []
