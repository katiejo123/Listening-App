"""Away mode: nobody's home. Listening and suggestions pause until you're back, and chosen lights and blinds move around
like someone lives there. Only plain lights, plugs and blinds are ever moved; locks, doors and alarms never are."""
from __future__ import annotations

import datetime as dt
import json
import random
import time

from . import commands as K
from . import config as C
from . import control
from .db import kv_get, kv_set


def until(con) -> float:
    return float(kv_get(con, "away_until", "0") or 0)


def active(con, now: float | None = None) -> bool:
    return until(con) > (now if now is not None else time.time())


def start(cfg: dict, con, back: float) -> None:
    from .capture import pause_file

    kv_set(con, "away_until", str(back))
    kv_set(con, "away_state", "{}")
    pause_file(cfg).write_text(json.dumps({"until": back}))  # nobody home, nothing to listen to


def stop(cfg: dict, con) -> None:
    from .capture import pause_file

    kv_set(con, "away_until", "0")
    pause_file(cfg).unlink(missing_ok=True)


def eligible(cfg: dict) -> list[dict]:
    """Devices that may be moved around: lights, plugs and blinds that aren't security-related."""
    out = []
    for d in K.build_devices(cfg):
        if d["name"] == "tv":
            continue  # the TV isn't a house light
        for s in d["sources"]:
            ent = str(s.get("entity", ""))
            if control.is_sensitive(d["name"], s):
                continue
            kind = "blinds" if ent.startswith("cover.") else "light" if ent.startswith(("light.", "switch.")) or s.get("type") in ("shelly", "tasmota") else None
            if kind:
                out.append({"name": d["name"], "kind": kind})
                break
    return out


def tick(cfg: dict, con, now: float | None = None, rng: random.Random | None = None) -> list[str]:
    """Called every few minutes while away. Returns what it did."""
    now = now if now is not None else time.time()
    if not active(con, now):
        return []
    rng = rng or random.Random()
    chosen = set(cfg["away"]["devices"])
    state = json.loads(kv_get(con, "away_state", "{}") or "{}")
    hour = dt.datetime.fromtimestamp(now).hour + dt.datetime.fromtimestamp(now).minute / 60
    did = []
    for d in eligible(cfg):
        if d["name"] not in chosen:
            continue
        cur = state.get(d["name"])
        if d["kind"] == "blinds":
            want = "open" if 8 <= hour < 18 else "close"
            if cur != want:
                K.run_action(cfg, want, d["name"])
                state[d["name"]] = want
                did.append(f"{d['name']} {want}")
        else:
            if 17.5 <= hour < 23:
                want = "on" if cur is None else ("off" if cur == "on" else "on") if rng.random() < 0.2 else cur
                if want != cur:
                    K.run_action(cfg, want, d["name"])
                    state[d["name"]] = want
                    did.append(f"{d['name']} {want}")
            elif cur != "off":
                K.run_action(cfg, "off", d["name"])
                state[d["name"]] = "off"
                did.append(f"{d['name']} off")
    kv_set(con, "away_state", json.dumps(state))
    return did
