from __future__ import annotations

import sqlite3

from .config import data_path

SCHEMA = """
CREATE TABLE IF NOT EXISTS transcript(
    id INTEGER PRIMARY KEY, ts REAL NOT NULL, text TEXT NOT NULL, analyzed INTEGER NOT NULL DEFAULT 0,
    speaker TEXT, tv INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS transcript_ts ON transcript(ts);
CREATE TABLE IF NOT EXISTS suggestions(
    id INTEGER PRIMARY KEY, created REAL NOT NULL, day TEXT NOT NULL, kind TEXT NOT NULL,
    key TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL, due TEXT, priority INTEGER NOT NULL DEFAULT 3,
    status TEXT NOT NULL, source TEXT NOT NULL DEFAULT 'claude', train_ids TEXT NOT NULL DEFAULT '',
    hide_from TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS suggestions_key ON suggestions(key, created);
CREATE TABLE IF NOT EXISTS mentions(key TEXT NOT NULL, day TEXT NOT NULL, PRIMARY KEY(key, day));
-- training stores embeddings only, never transcript text
CREATE TABLE IF NOT EXISTS training(
    id INTEGER PRIMARY KEY, created REAL NOT NULL, embedding BLOB NOT NULL,
    label INTEGER NOT NULL, weight REAL NOT NULL DEFAULT 1.0, source TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS reminders(
    id INTEGER PRIMARY KEY, due REAL NOT NULL, text TEXT NOT NULL, sent INTEGER NOT NULL DEFAULT 0,
    suggestion_id INTEGER);
-- voiceprints (biometric data): local only, never sent anywhere
CREATE TABLE IF NOT EXISTS voices(
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, embedding BLOB NOT NULL, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS events(
    id INTEGER PRIMARY KEY, ts REAL NOT NULL, kind TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS events_ts ON events(ts);
-- Google sync bookkeeping: which list item is which Google task (no transcript text, only list items you accepted)
CREATE TABLE IF NOT EXISTS gtasks(
    list TEXT NOT NULL, item TEXT NOT NULL, person TEXT NOT NULL, task_id TEXT NOT NULL,
    done INTEGER NOT NULL DEFAULT 0, gone INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(list, item, person));
CREATE TABLE IF NOT EXISTS gtasklists(
    list TEXT NOT NULL, person TEXT NOT NULL, tasklist_id TEXT NOT NULL, PRIMARY KEY(list, person));
CREATE TABLE IF NOT EXISTS gevents(
    suggestion_id INTEGER PRIMARY KEY, event_id TEXT NOT NULL, calendar_id TEXT NOT NULL, owner TEXT NOT NULL,
    link TEXT, created REAL NOT NULL);
-- where things are bought and which aisle, learned from what you enter (item names only)
CREATE TABLE IF NOT EXISTS place_memory(
    item TEXT NOT NULL, store TEXT NOT NULL, aisle TEXT NOT NULL DEFAULT '', n INTEGER NOT NULL DEFAULT 1,
    last REAL NOT NULL DEFAULT 0, PRIMARY KEY(item, store));
-- fridge: readings only. Photos are never stored; they are read and discarded.
CREATE TABLE IF NOT EXISTS fridge_scans(
    id INTEGER PRIMARY KEY, ts REAL NOT NULL, camera TEXT NOT NULL, backend TEXT NOT NULL, n_items INTEGER NOT NULL DEFAULT 0,
    audited INTEGER NOT NULL DEFAULT 0, agreement REAL, note TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS fridge_scans_ts ON fridge_scans(ts);
CREATE TABLE IF NOT EXISTS fridge_items(
    item TEXT PRIMARY KEY, label TEXT NOT NULL, level TEXT NOT NULL, prev_level TEXT NOT NULL DEFAULT '', count INTEGER,
    conf REAL NOT NULL DEFAULT 0, seen REAL NOT NULL, camera TEXT NOT NULL DEFAULT '', ignored INTEGER NOT NULL DEFAULT 0,
    snooze_until REAL NOT NULL DEFAULT 0, user_set INTEGER NOT NULL DEFAULT 0,
    expires TEXT, expires_conf REAL, added REAL, est_expires TEXT);
CREATE TABLE IF NOT EXISTS fridge_fix(
    id INTEGER PRIMARY KEY, ts REAL NOT NULL, item TEXT NOT NULL, claimed TEXT NOT NULL, truth TEXT NOT NULL, backend TEXT NOT NULL);
-- PIN approvals for risky voice commands. The PIN itself is never stored here.
CREATE TABLE IF NOT EXISTS approvals(
    id TEXT PRIMARY KEY, ts REAL NOT NULL, device TEXT NOT NULL, action TEXT NOT NULL, spoken TEXT NOT NULL DEFAULT '',
    value REAL, who TEXT NOT NULL DEFAULT '', expires REAL NOT NULL, status TEXT NOT NULL DEFAULT 'pending', note TEXT NOT NULL DEFAULT '');
-- what was bought, and when (from ticking items off the grocery list), and the latest price you entered
CREATE TABLE IF NOT EXISTS purchases(
    id INTEGER PRIMARY KEY, ts REAL NOT NULL, item TEXT NOT NULL, label TEXT NOT NULL, store TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS purchases_item ON purchases(item, ts);
CREATE TABLE IF NOT EXISTS prices(
    item TEXT NOT NULL, store TEXT NOT NULL DEFAULT '', price REAL NOT NULL, ts REAL NOT NULL, PRIMARY KEY(item, store));
-- the phone app: messages waiting for it, and the phones that are paired
CREATE TABLE IF NOT EXISTS outbox(
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, person TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL,
    title TEXT NOT NULL, body TEXT NOT NULL DEFAULT '', ref TEXT NOT NULL DEFAULT '', actions TEXT NOT NULL DEFAULT '[]',
    priority INTEGER NOT NULL DEFAULT 3, expires REAL);
CREATE TABLE IF NOT EXISTS devices(
    id TEXT PRIMARY KEY, name TEXT NOT NULL, person TEXT NOT NULL DEFAULT '', token_hash TEXT NOT NULL UNIQUE,
    created REAL NOT NULL, last_seen REAL NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
"""


def _migrate(con: sqlite3.Connection) -> None:
    def cols(table: str) -> set[str]:
        return {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}

    if "speaker" not in cols("transcript"):
        con.execute("ALTER TABLE transcript ADD COLUMN speaker TEXT")
    if "tv" not in cols("transcript"):
        con.execute("ALTER TABLE transcript ADD COLUMN tv INTEGER NOT NULL DEFAULT 0")
    if "meta" not in cols("suggestions"):
        con.execute("ALTER TABLE suggestions ADD COLUMN meta TEXT NOT NULL DEFAULT ''")
    if "hide_from" not in cols("suggestions"):
        con.execute("ALTER TABLE suggestions ADD COLUMN hide_from TEXT NOT NULL DEFAULT ''")
    if "added" not in cols("fridge_items"):
        con.execute("ALTER TABLE fridge_items ADD COLUMN added REAL")
        con.execute("ALTER TABLE fridge_items ADD COLUMN est_expires TEXT")
    con.commit()


def connect(cfg: dict) -> sqlite3.Connection:
    con = sqlite3.connect(data_path(cfg, "kitchen.db"), timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    _migrate(con)
    return con


def kv_get(con: sqlite3.Connection, k: str, default: str | None = None) -> str | None:
    row = con.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    return row["v"] if row else default


def kv_set(con: sqlite3.Connection, k: str, v: str) -> None:
    con.execute("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))
    con.commit()
