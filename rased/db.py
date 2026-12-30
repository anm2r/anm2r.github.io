"""قاعدة بيانات SQLite (WAL) — تحفظ المنافسات والجولات والتقييمات بين عمليات التشغيل."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS market_offers (
  source TEXT NOT NULL, source_key TEXT NOT NULL, group_id TEXT NOT NULL,
  title TEXT NOT NULL, city TEXT NOT NULL, url TEXT NOT NULL, end_date TEXT NOT NULL,
  kind TEXT NOT NULL, description TEXT NOT NULL, first_seen TEXT NOT NULL, active INTEGER NOT NULL,
  PRIMARY KEY (source, source_key)
);
CREATE INDEX IF NOT EXISTS market_groups ON market_offers(group_id);
CREATE TABLE IF NOT EXISTS market_alerts (group_id TEXT PRIMARY KEY, pending INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS kv (
  key TEXT PRIMARY KEY,
  value TEXT
);
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  slot_date TEXT,              -- YYYY-MM-DD بتوقيت مكة
  slot_time TEXT,              -- HH:MM أو NULL للجولة اليدوية
  kind TEXT NOT NULL,          -- scheduled | manual | test
  attempt INTEGER DEFAULT 1,
  started_at TEXT NOT NULL,
  finished_at TEXT,
  status TEXT NOT NULL,        -- running | ok | partial | failed
  covered_from TEXT,           -- أقدم تاريخ نشر وصل إليه الفحص
  watermark_used TEXT,         -- آخر فحص ناجح استُؤنف منه
  pages INTEGER DEFAULT 0,
  fetched INTEGER DEFAULT 0,
  new_count INTEGER DEFAULT 0,
  changes INTEGER DEFAULT 0,
  used_browser INTEGER DEFAULT 0,
  error TEXT
);
CREATE INDEX IF NOT EXISTS runs_slot ON runs(slot_date, slot_time);

CREATE TABLE IF NOT EXISTS tenders (
  ref TEXT PRIMARY KEY,        -- الرقم المرجعي (مفتاح إزالة التكرار)
  tender_id INTEGER,
  id_str TEXT,
  name TEXT,
  agency TEXT,
  branch TEXT,
  activity TEXT,
  ttype TEXT,
  booklet_price REAL,
  published_at TEXT,
  last_enquiry TEXT,
  deadline TEXT,
  opening TEXT,
  regions TEXT DEFAULT '[]',
  cities TEXT DEFAULT '[]',
  place_details TEXT,
  activities TEXT DEFAULT '[]',
  classification TEXT,         -- نص مجال التصنيف كما في اعتماد
  class_required INTEGER,      -- 1 مطلوب، 0 غير مطلوب، NULL لم يُقرأ
  details_ok INTEGER DEFAULT 0,
  first_seen_run INTEGER,
  first_seen_at TEXT,
  last_seen_at TEXT,
  last_checked_at TEXT,
  raw TEXT
);
CREATE INDEX IF NOT EXISTS tenders_first_seen ON tenders(first_seen_at);

CREATE TABLE IF NOT EXISTS tender_changes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ref TEXT NOT NULL,
  field TEXT NOT NULL,         -- deadline | classification
  old TEXT,
  new TEXT,
  detected_at TEXT NOT NULL,
  run_id INTEGER
);

CREATE TABLE IF NOT EXISTS feedback (
  ref TEXT PRIMARY KEY,
  decision TEXT NOT NULL,      -- fits | not_fit | applying
  reason TEXT,
  note TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS feedback_history (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ref TEXT NOT NULL,
  decision TEXT,
  reason TEXT,
  note TEXT,
  at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS alerts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ref TEXT NOT NULL,
  kind TEXT NOT NULL,          -- new_fit | change
  fingerprint TEXT NOT NULL,
  sent_at TEXT NOT NULL,
  channels TEXT,
  run_id INTEGER
);
CREATE INDEX IF NOT EXISTS alerts_ref ON alerts(ref);

CREATE TABLE IF NOT EXISTS reports (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  report_date TEXT NOT NULL,
  kind TEXT NOT NULL,          -- daily | test
  coverage TEXT NOT NULL,      -- full | partial | failed
  window_from TEXT,
  cutoff TEXT NOT NULL,        -- كل ما اكتُشف حتى هذه اللحظة دخل التقرير
  last_success TEXT,
  new_count INTEGER,
  cand_count INTEGER,
  subject TEXT,
  sent_at TEXT,
  channels TEXT,
  error TEXT
);

CREATE TABLE IF NOT EXISTS push_subs (
  endpoint TEXT PRIMARY KEY,
  keys TEXT NOT NULL,
  ua TEXT,
  created_at TEXT NOT NULL
);
"""


def connect(path: Path | str) -> sqlite3.Connection:
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path), timeout=30, isolation_level=None, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA busy_timeout=30000")
    con.execute("PRAGMA foreign_keys=ON")
    con.executescript(SCHEMA)
    from .awards import SCHEMA as award_schema
    con.executescript(award_schema)
    _migrate(con)
    return con


# أعمدة أُضيفت بعد الإصدار الأول — تُضاف لقواعد البيانات القائمة دون فقد بياناتها
_ADDED_COLUMNS = {
    "tenders": [("contract_duration", "TEXT"),        # «مدة العقد» من صفحة المنافسة
                ("basic_ok", "INTEGER DEFAULT 0")],   # قُرئت المعلومات الأساسية؟
}


def _migrate(con: sqlite3.Connection) -> None:
    for table, cols in _ADDED_COLUMNS.items():
        have = {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}
        for name, decl in cols:
            if name not in have:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")


def kv_get(con: sqlite3.Connection, key: str, default=None):
    r = con.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
    return json.loads(r["value"]) if r and r["value"] is not None else default


def kv_set(con: sqlite3.Connection, key: str, value) -> None:
    con.execute("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, json.dumps(value, ensure_ascii=False)))


def row_to_dict(r: sqlite3.Row | None) -> dict | None:
    if r is None:
        return None
    d = dict(r)
    for k in ("regions", "cities", "activities"):
        if k in d and isinstance(d[k], str):
            try:
                d[k] = json.loads(d[k])
            except json.JSONDecodeError:
                d[k] = []
    return d
