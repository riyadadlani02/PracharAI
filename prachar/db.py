import json
import os
import sqlite3
from contextlib import contextmanager

DB_PATH = os.getenv("PRACHAR_DB", "prachar.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS businesses (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  category TEXT NOT NULL,
  city TEXT NOT NULL,
  phone TEXT NOT NULL,
  lang TEXT NOT NULL DEFAULT 'hi',
  color1 TEXT NOT NULL DEFAULT '#0f5c55',
  color2 TEXT NOT NULL DEFAULT '#d98a12',
  avg_ticket INTEGER NOT NULL DEFAULT 500,
  baseline_enquiries INTEGER NOT NULL DEFAULT 0,
  state TEXT NOT NULL DEFAULT '',
  token TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS businesses_phone ON businesses(phone);
CREATE TABLE IF NOT EXISTS campaigns (
  id INTEGER PRIMARY KEY,
  business_id INTEGER NOT NULL REFERENCES businesses(id),
  brief TEXT NOT NULL,
  lang TEXT NOT NULL,
  code TEXT NOT NULL UNIQUE,
  data TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'draft',
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  published_at TEXT
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY,
  campaign_id INTEGER NOT NULL REFERENCES campaigns(id),
  kind TEXT NOT NULL CHECK (kind IN ('click', 'redeem')),
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS photos (
  id INTEGER PRIMARY KEY,
  business_id INTEGER NOT NULL REFERENCES businesses(id),
  jpeg BLOB NOT NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


@contextmanager
def conn():
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    try:
        yield c
        c.commit()
    finally:
        c.close()


def init():
    with conn() as c:
        c.executescript(SCHEMA)


def one(sql, *args):
    with conn() as c:
        row = c.execute(sql, args).fetchone()
    return dict(row) if row else None


def all_(sql, *args):
    with conn() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


def run(sql, *args):
    with conn() as c:
        return c.execute(sql, args).lastrowid


def business(bid):
    return one("SELECT * FROM businesses WHERE id = ?", bid)


def delete_business(bid):
    with conn() as c:
        c.execute("DELETE FROM events WHERE campaign_id IN (SELECT id FROM campaigns WHERE business_id = ?)", (bid,))
        c.execute("DELETE FROM campaigns WHERE business_id = ?", (bid,))
        c.execute("DELETE FROM photos WHERE business_id = ?", (bid,))
        c.execute("DELETE FROM businesses WHERE id = ?", (bid,))


def latest_photo(bid):
    row = one("SELECT id FROM photos WHERE business_id = ? ORDER BY id DESC LIMIT 1", bid)
    return row and row["id"]


def photo(pid):
    row = one("SELECT jpeg FROM photos WHERE id = ?", pid)
    return row and row["jpeg"]


def business_by_phone(phone):
    return one("SELECT * FROM businesses WHERE phone = ?", phone)


def _campaign(row):
    if row:
        row["data"] = json.loads(row["data"])
    return row


def campaign(cid):
    return _campaign(one("SELECT * FROM campaigns WHERE id = ?", cid))


def campaign_by_code(code):
    return _campaign(one("SELECT * FROM campaigns WHERE code = ?", code))
