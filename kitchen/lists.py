"""The household lists, stored as plain markdown checklists in the data folder.

A line looks like:   - [ ] Chips {Costco | 3} (2026-12-02)
where {store | aisle} is optional and either part may be blank, so the files stay readable in any app.
"""
from __future__ import annotations

import datetime as dt
import re
import time

from .config import data_path

NAMES = ["grocery", "gifts", "events", "reminders", "habits"]
LABELS = {"grocery": "Grocery", "gifts": "Gifts", "events": "Events", "reminders": "Reminders", "habits": "Habits"}
_ITEM = re.compile(r"^- \[( |x)\] (.*?)(?: \{([^|}]*)(?:\|([^}]*))?\})?(?: \((\d{4}-\d{2}-\d{2})\))?$")
_STOP = {"more", "some", "a", "an", "the", "of", "extra", "another", "any"}


# ------------------------------------------------------------------------------------------ cleaning + matching
def clean(s: str | None, n: int = 60) -> str:
    return re.sub(r"[{}|()\[\]\n\r]", " ", s or "").strip()[:n].strip()


def _sing(w: str) -> str:
    if len(w) > 3 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 4 and w.endswith(("ches", "shes", "sses", "xes", "zes", "oes")):
        return w[:-2]
    if len(w) > 2 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def norm_text(t: str) -> str:
    t = (t or "").split(" - ")[0]  # "Potatoes - 4 large": the quantity isn't part of the identity
    return " ".join(_sing(w) for w in re.findall(r"[a-z0-9]+", (t or "").lower()) if w not in _STOP)


def norm_store(s: str) -> str:
    return _sing(re.sub(r"[^a-z0-9]", "", (s or "").lower()))


def pretty(s: str) -> str:
    return " ".join(w[:1].upper() + w[1:] for w in clean(s, 40).split())


def canon_store(name: str, known: list[str]) -> str:
    """Map 'costco wholesale', 'Costco', 'costco' to the spelling the household already uses."""
    n = norm_store(name)
    if not n:
        return ""
    for k in known:
        kn = norm_store(k)
        if kn == n or (min(len(kn), len(n)) >= 4 and (kn.startswith(n) or n.startswith(kn))):
            return k
    return pretty(name)


def ikey(it: dict) -> str:
    """Identity of a list item: the thing and where it's bought. 'Chips at Costco' and 'Chips at Trader Joe's' differ."""
    return " ".join(it["text"].lower().split()) + ("@" + norm_store(it.get("store", "")) if it.get("store") else "")


def key(text: str) -> str:
    return " ".join(text.lower().split())


def aisle_sort_key(a: str):
    a = (a or "").strip()
    if not a:
        return (2, 0, "")
    m = re.match(r"\d+", a)
    return (0, int(m.group()), a.lower()) if m else (1, 0, a.lower())


# ------------------------------------------------------------------------------------------ files
def path(cfg: dict, name: str):
    if name not in NAMES:
        raise KeyError(name)
    return data_path(cfg, "lists", f"{name}.md")


def read(cfg: dict, name: str) -> list[dict]:
    p = path(cfg, name)
    if not p.exists():
        return []
    items = []
    for line in p.read_text(encoding="utf-8").splitlines():
        m = _ITEM.match(line.rstrip())
        if m:
            items.append({"i": len(items), "done": m.group(1) == "x", "text": m.group(2), "store": (m.group(3) or "").strip(),
                          "aisle": (m.group(4) or "").strip(), "date": m.group(5)})
    return items


def write(cfg: dict, name: str, items: list[dict]) -> None:
    p = path(cfg, name)
    p.parent.mkdir(exist_ok=True)
    out = []
    for i in items:
        meta = f" {{{i.get('store', '')} | {i.get('aisle', '')}}}" if i.get("store") or i.get("aisle") else ""
        out.append(f"- [{'x' if i['done'] else ' '}] {i['text']}{meta}" + (f" ({i['date']})" if i.get("date") else "") + "\n")
    p.write_text("".join(out), encoding="utf-8")


# ------------------------------------------------------------------------------------------ memory of where things are
def remember(con, text: str, store: str, aisle: str = "", now: float | None = None) -> None:
    if con is None or not store:
        return
    n = norm_text(text)
    now = now if now is not None else time.time()
    con.execute("INSERT INTO place_memory(item,store,aisle,n,last) VALUES(?,?,?,1,?) ON CONFLICT(item,store) DO UPDATE SET "
                "aisle=CASE WHEN excluded.aisle!='' THEN excluded.aisle ELSE aisle END, n=n+1, last=excluded.last",
                (n, store, aisle, now))
    con.commit()


def recall_aisle(con, text: str, store: str) -> str:
    if con is None or not store:
        return ""
    r = con.execute("SELECT aisle FROM place_memory WHERE item=? AND store=?", (norm_text(text), store)).fetchone()
    return r["aisle"] if r else ""


def recall_store(con, text: str) -> str:
    """The store this item is always bought at, but only when there has only ever been one."""
    if con is None:
        return ""
    rows = con.execute("SELECT store FROM place_memory WHERE item=?", (norm_text(text),)).fetchall()
    return rows[0]["store"] if len(rows) == 1 else ""


def known_stores(cfg: dict, con=None) -> list[str]:
    seen: dict[str, int] = {}
    for s in cfg.get("lists", {}).get("stores", []):
        seen[s] = seen.get(s, 0) + 1000
    if con is not None:
        for r in con.execute("SELECT store, SUM(n) c FROM place_memory GROUP BY store"):
            seen[r["store"]] = seen.get(r["store"], 0) + r["c"]
    for name in NAMES:
        for it in read(cfg, name):
            if it["store"]:
                seen[it["store"]] = seen.get(it["store"], 0) + 1
    return [s for s, _ in sorted(seen.items(), key=lambda kv: (-kv[1], kv[0].lower()))]


def known_aisles(con) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    if con is not None:
        for r in con.execute("SELECT store, aisle FROM place_memory WHERE aisle!='' GROUP BY store, aisle ORDER BY store, aisle"):
            out.setdefault(r["store"], []).append(r["aisle"])
    return out


# ------------------------------------------------------------------------------------------ adding
def add_or_restock(cfg: dict, name: str, text: str, store: str = "", aisle: str = "", con=None, done: bool = False,
                   now: float | None = None) -> tuple[str, dict]:
    """Add an item, or recognise it is already there. Returns (action, item) where action is
    'added', 'already' (nothing to do), 'restocked' (it was ticked off, now needed again) or 'assigned'
    (an item with no store gets the store that was just said)."""
    text = clean(text, 140)
    if not text:
        raise ValueError("empty")
    known = known_stores(cfg, con)
    store = canon_store(store, known) if store else ""
    aisle = clean(aisle, 40)
    items = read(cfg, name)
    nt = norm_text(text)
    cands = [i for i in items if norm_text(i["text"]) == nt]
    pick, action = None, None
    if store:
        same = [i for i in cands if norm_store(i["store"]) == norm_store(store)]
        blank = [i for i in cands if not i["store"]]
        if same:
            pick = same[0]
        elif blank:
            pick = blank[0]
            pick["store"], action = store, "assigned"
    elif cands:
        open_ = [i for i in cands if not i["done"]]
        if open_:
            pick = open_[0]  # something matching is already needed; don't double it up
        else:  # all ticked off: bring back the one bought most recently, i.e. the one we have a history for
            last = {r["store"]: r["last"] for r in con.execute("SELECT store,last FROM place_memory WHERE item=?", (nt,))} if con else {}
            pick = max(cands, key=lambda i: last.get(i["store"], 0))
    if pick is not None:
        if pick["done"] and not done:
            pick["done"], action = False, "restocked"
        elif action is None:
            action = "already"
        if aisle and not pick["aisle"]:
            pick["aisle"] = aisle
        if action != "already" or aisle:
            write(cfg, name, items)
        remember(con, text, pick["store"], pick["aisle"], now)
        return action, pick
    store = store or recall_store(con, text)
    aisle = aisle or recall_aisle(con, text, store)
    it = {"i": len(items), "done": done, "text": text, "store": store, "aisle": aisle, "date": dt.date.today().isoformat()}
    items.append(it)
    write(cfg, name, items)
    remember(con, text, store, aisle, now)
    return "added", it


def add(cfg: dict, name: str, text: str, done: bool = False) -> None:
    """Plain add with no matching (kept for callers that don't care about stores)."""
    items = read(cfg, name)
    items.append({"i": len(items), "done": done, "text": clean(text, 140), "store": "", "aisle": "",
                  "date": dt.date.today().isoformat()})
    write(cfg, name, items)
