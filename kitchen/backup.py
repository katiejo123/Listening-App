"""Backup and restore of everything the kitchen has learned and everyone's lists.

Included: the database (events, suggestions, reactions, voices, fridge history), lists, recipes, the learned filter and
your local settings. NOT included: the models (they download again), logs, and anything in Windows Credential Manager
(your Anthropic key, Google sign-ins, Home Assistant token, approval PIN). Those are re-entered after a restore, which
keeps a stolen backup from opening your doors."""
from __future__ import annotations

import datetime as dt
import logging
import sqlite3
import tempfile
import time
import zipfile
from pathlib import Path

from . import config as C

log = logging.getLogger("kitchen.backup")
KEEP = 6
MARK = "kitchen-backup-v1"


def backups_dir(cfg: dict) -> Path:
    p = C.data_path(cfg, "backups")
    p.mkdir(exist_ok=True)
    return p


def make(cfg: dict, dest: Path | None = None, now: float | None = None) -> Path:
    now = now if now is not None else time.time()
    stamp = dt.datetime.fromtimestamp(now).strftime("%Y-%m-%d-%H%M")
    dest = Path(dest) if dest else backups_dir(cfg) / f"kitchen-{stamp}.zip"
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        snap = Path(tmp) / "kitchen.db"
        src = sqlite3.connect(C.data_path(cfg, "kitchen.db"))
        out = sqlite3.connect(snap)
        with out:
            src.backup(out)  # a consistent copy even while the listener is writing
        out.close()
        src.close()
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr(MARK, "1")
            z.write(snap, "data/kitchen.db")
            for name in ("recipes.json", "filter.joblib"):
                p = C.data_path(cfg, name)
                if p.exists():
                    z.write(p, "data/" + name)
            lists = C.data_path(cfg, "lists")
            if lists.exists():
                for p in sorted(lists.glob("*.md")):
                    z.write(p, "data/lists/" + p.name)
            loc = C._local_path()
            if loc.exists():
                z.write(loc, "config.local.toml")
    import os

    os.utime(dest, (now, now))
    return dest


def prune(cfg: dict, keep: int = KEEP) -> None:
    files = sorted(backups_dir(cfg).glob("kitchen-*.zip"))
    for p in files[:-keep]:
        p.unlink(missing_ok=True)


def last_backup(cfg: dict) -> float | None:
    files = sorted(backups_dir(cfg).glob("kitchen-*.zip"))
    return files[-1].stat().st_mtime if files else None


def auto(cfg: dict, now: float | None = None, every_days: int = 7) -> Path | None:
    """Called by `kitchen remind`: a fresh backup about once a week, keeping the last few."""
    now = now if now is not None else time.time()
    last = last_backup(cfg)
    if last is not None and now - last < every_days * 86400:
        return None
    p = make(cfg, now=now)
    prune(cfg)
    log.info("weekly backup written: %s", p.name)
    return p


def restore(cfg: dict, src: Path, force: bool = False) -> list[str]:
    """Put a backup back. Refuses to overwrite an existing database unless force is set."""
    src = Path(src)
    done = []
    with zipfile.ZipFile(src) as z:
        names = z.namelist()
        if MARK not in names:
            raise ValueError("That doesn't look like a Kitchen backup.")
        db = C.data_path(cfg, "kitchen.db")
        if db.exists() and db.stat().st_size > 0 and not force:
            raise ValueError("This computer already has Kitchen data. Use --force to replace it (a backup is made first).")
        if db.exists() and force:
            make(cfg, now=time.time() - 1)  # safety copy of what is there now
        for n in names:
            if n == MARK or n.endswith("/"):
                continue
            if n.startswith("data/"):
                target = C.data_path(cfg, *n[5:].split("/"))
                if C.data_path(cfg).resolve() not in target.resolve().parents:
                    raise ValueError("Unsafe path in backup: " + n)
            elif n == "config.local.toml":
                target = C._local_path()
                if target.exists() and not force:
                    target = target.with_name("config.local.toml.restored")
            else:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(z.read(n))
            done.append(n)
    return done
