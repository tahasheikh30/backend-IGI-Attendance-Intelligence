"""
SQLite storage layer for the attendance system.

Every uploaded Excel file is parsed into per-employee, per-day rows and
upserted into the `attendance` table keyed on (emp_no, date). Re-uploading
a period updates those rows in place; new dates are simply appended. This
is what gives us a rolling history instead of only ever seeing the last
upload. `retention_days` controls how far back queries will look by
default (365 = one year) -- rows older than that are not deleted, just
excluded from the default analytics window, so nothing is silently lost.
"""

import sqlite3
import os
from contextlib import contextmanager

# DATA_DIR lets a deploy target point the database at a persistent volume
# instead of the app's own (often ephemeral) filesystem — see README's
# Deployment section for why this matters on Railway/Render specifically.
DATA_DIR = os.environ.get("DATA_DIR", os.path.dirname(__file__))
os.makedirs(DATA_DIR, exist_ok=True)
DB_PATH = os.path.join(DATA_DIR, "attendance.db")
RETENTION_DAYS = 365

SCHEMA = """
CREATE TABLE IF NOT EXISTS employees (
    emp_no TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    dept TEXT NOT NULL,
    grade TEXT,
    status TEXT
);

CREATE TABLE IF NOT EXISTS attendance (
    emp_no TEXT NOT NULL,
    date TEXT NOT NULL,          -- ISO yyyy-mm-dd
    day_name TEXT,
    shift TEXT,
    shift_start TEXT,
    shift_end TEXT,
    time_in TEXT,
    time_out TEXT,
    late_min INTEGER DEFAULT 0,
    early_min INTEGER DEFAULT 0,
    ot_min INTEGER DEFAULT 0,
    code TEXT NOT NULL,          -- P L E M V R H  (see ingest.py)
    remarks TEXT,
    upload_batch_id INTEGER,
    PRIMARY KEY (emp_no, date)
);

CREATE TABLE IF NOT EXISTS upload_batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    filename TEXT,
    uploaded_at TEXT,
    period_start TEXT,
    period_end TEXT,
    row_count INTEGER,
    employee_count INTEGER
);

CREATE INDEX IF NOT EXISTS idx_attendance_date ON attendance(date);
CREATE INDEX IF NOT EXISTS idx_attendance_emp ON attendance(emp_no);
"""


def init_db():
    with get_conn() as conn:
        conn.executescript(SCHEMA)


@contextmanager
def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()
