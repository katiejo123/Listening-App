"""One short morning message, and a weekly summary. Both are real messages, so they count toward the daily cap and
are not sent while you're away or in practice mode."""
from __future__ import annotations

import datetime as dt
import time

from . import config as C
from . import lists as L
from . import meals, shopping
from .analyze import _away, _budget
from .db import kv_get, kv_set


def _today_items(con, now: float) -> list[str]:
    d0 = dt.datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
    lo, hi = d0.timestamp(), d0.timestamp() + 86400
    out = []
    for r in con.execute("SELECT text FROM reminders WHERE due>=? AND due<? ORDER BY due", (lo, hi)):
        out.append(r["text"])
    day = d0.date().isoformat()
    for r in con.execute("SELECT title,due FROM suggestions WHERE status='accepted' AND kind IN ('event','appointment') AND due LIKE ? ORDER BY due",
                         (day + "%",)):
        t = r["due"][11:16]
        out.append(r["title"] + (f" at {dt.datetime.strptime(t, '%H:%M').strftime('%I:%M %p').lstrip('0')}" if t and t != "00:00" else ""))
    return out


def build(cfg: dict, con, now: float | None = None) -> dict:
    now = now if now is not None else time.time()
    lines = []
    today = _today_items(con, now)
    if today:
        lines.append("Today: " + "; ".join(today) + ".")
    fr = meals.fridge_state(con, now)
    soon = sorted((v for v in fr.values() if v["days"] is not None and v["days"] <= 2), key=lambda v: v["days"])
    if soon:
        lines.append("Use soon: " + ", ".join(f"{v['label']} ({'past its date' if v['days'] < 0 else 'today' if v['days'] == 0 else 'tomorrow' if v['days'] == 1 else 'in 2 days'})" for v in soon[:4]) + ".")
    todo = [i for i in L.read(cfg, "grocery") if not i["done"]]
    if todo:
        stores = {}
        for i in todo:
            stores[i["store"] or "any store"] = stores.get(i["store"] or "any store", 0) + 1
        lines.append(f"Grocery list: {len(todo)} {'item' if len(todo) == 1 else 'items'}" + (" (" + ", ".join(f"{n} {s}" for s, n in sorted(stores.items(), key=lambda x: -x[1])[:3]) + ")" if len(stores) > 1 or "any store" not in stores else "") + ".")
    ideas = [i for i in meals.ideas(cfg, con, now, 3) if i["uses_soon"] or i["ready"]]
    if ideas:
        lines.append("Dinner idea: " + ideas[0]["name"] + ".")
    return {"title": "Good morning", "lines": lines, "body": "\n".join(lines) or "Nothing needs your attention today."}


def send_morning(cfg: dict, con, notifier, now: float | None = None) -> bool:
    now = now if now is not None else time.time()
    b = cfg["briefing"]
    if not b["enabled"] or _away(con, now):
        return False
    hh, mm = (int(x) for x in b["time"].split(":"))
    due = dt.datetime.fromtimestamp(now).replace(hour=hh, minute=mm, second=0, microsecond=0).timestamp()
    day = C.day_of(now)
    if now < due or now > due + 5 * 3600 or kv_get(con, "briefing_day") == day:
        return False
    if _budget(con, {**cfg, "analysis": {**cfg["analysis"], "notify_hours": "00:00-23:59"}}, now) <= 0:
        return False  # the daily cap is the cap
    msg = build(cfg, con, now)
    kv_set(con, "briefing_day", day)
    dry = cfg["general"].get("dry_run")
    ok = True
    if dry:
        notifier._record("[dry run] " + msg["title"], msg["body"])
    else:
        ok = notifier.send_private(b["who"] or None, msg["title"], msg["body"])
    con.execute("INSERT INTO suggestions(created,day,kind,key,title,body,priority,status,source) VALUES(?,?,'reminder',?,?,?,3,?,'briefing')",
                (now, day, f"briefing:{day}", msg["title"], msg["body"], "dryrun" if dry else "sent"))
    con.commit()
    return bool(ok)


# ------------------------------------------------------------------------------------------ weekly digest
def digest(cfg: dict, con, now: float | None = None, days: int = 7) -> dict:
    now = now if now is not None else time.time()
    since = now - days * 86400
    st = {r["status"]: r["c"] for r in con.execute(
        "SELECT status, COUNT(*) c FROM suggestions WHERE created>=? AND source NOT IN ('briefing','digest') GROUP BY status", (since,))}
    sent = sum(v for k, v in st.items() if k not in ("held", "dryrun"))
    acc, dis, wrong = st.get("accepted", 0), st.get("dismissed", 0), st.get("wrong", 0)
    kinds = [(r["kind"], r["c"]) for r in con.execute(
        "SELECT kind, COUNT(*) c FROM suggestions WHERE created>=? AND status='accepted' GROUP BY kind ORDER BY c DESC", (since,))]
    sp = shopping.spending(con, now, days)
    from . import fridge

    avg, n = fridge.rolling_agreement(con, cfg)
    lines = []
    if sent:
        lines.append(f"{sent} {'suggestion' if sent == 1 else 'suggestions'} sent: {acc} accepted, {dis} dismissed, {wrong} marked wrong.")
    else:
        lines.append("No suggestions this week.")
    if kinds:
        lines.append("Most useful: " + ", ".join(f"{k} ({c})" for k, c in kinds[:3]) + ".")
    if wrong > acc and sent >= 4:
        lines.append("More were marked wrong than accepted. It's learning from each one, and it's worth a look at what it keeps getting wrong.")
    if sp["items"]:
        lines.append(f"Shopping: {sp['items']} items bought" + (f", about ${sp['total']:.2f} where prices are known." if sp["total"] else "."))
    if n:
        lines.append(f"Fridge reader agreement with Claude: {avg:.0%} over {n} checks." if avg is not None else "")
    lines = [x for x in lines if x]
    return {"title": "Your week in the kitchen", "lines": lines, "sent": sent, "accepted": acc, "dismissed": dis, "wrong": wrong,
            "body": "\n".join(lines)}


def send_digest(cfg: dict, con, notifier, now: float | None = None) -> bool:
    """Sunday evening, once."""
    now = now if now is not None else time.time()
    t = dt.datetime.fromtimestamp(now)
    year, week, _ = t.isocalendar()
    tag = f"{year}-{week}"
    if not cfg["digest"]["enabled"] or _away(con, now) or t.weekday() != 6 or not 18 <= t.hour < 21 or kv_get(con, "digest_week") == tag:
        return False
    msg = digest(cfg, con, now)
    kv_set(con, "digest_week", tag)
    if cfg["general"].get("dry_run"):
        notifier._record("[dry run] " + msg["title"], msg["body"])
        return True
    return bool(notifier.send_private(cfg["briefing"]["who"] or None, msg["title"], msg["body"]))
