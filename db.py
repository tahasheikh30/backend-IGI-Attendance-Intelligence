"""
PostgreSQL storage layer for the attendance system.

Every uploaded Excel file is parsed into per-employee, per-day rows and
upserted into the `attendance` table keyed on (emp_no, date). Re-uploading
a period updates those rows in place; new dates are simply appended. This
is what gives us a rolling history instead of only ever seeing the last
upload. `RETENTION_DAYS` controls how far back queries will look by
default (365 = one year) -- rows older than that are not deleted, just
excluded from the default analytics window, so nothing is silently lost.

Connects via DATABASE_URL (the standard env var name Railway, Render,
Heroku, and most Postgres hosts use) — see the README's Deployment
section for how to get one and set it up locally.
"""

import os
from contextlib import contextmanager

import psycopg2
import psycopg2.extras
from psycopg2.pool import ThreadedConnectionPool

RETENTION_DAYS = 365

DATABASE_URL = os.environ.get("DATABASE_URL")

SCHEMA = """
CREATE TABLE IF NOT EXISTS employees (
    emp_no TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    dept TEXT NOT NULL,
    grade TEXT,
    status TEXT,
    company TEXT
);

-- ADD COLUMN IF NOT EXISTS makes this safe to run on every startup, even
-- against a database created before the `company` column existed --
-- Postgres just no-ops if it's already there. This is the only "migration"
-- mechanism this app has; there's no separate migration runner.
ALTER TABLE employees ADD COLUMN IF NOT EXISTS company TEXT;

CREATE TABLE IF NOT EXISTS attendance (
    emp_no TEXT NOT NULL,
    date TEXT NOT NULL,          -- ISO yyyy-mm-dd (kept as text -- see note below)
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
    id SERIAL PRIMARY KEY,
    filename TEXT,
    uploaded_at TEXT,
    period_start TEXT,
    period_end TEXT,
    row_count INTEGER,
    employee_count INTEGER
);

CREATE INDEX IF NOT EXISTS idx_attendance_date ON attendance(date);
CREATE INDEX IF NOT EXISTS idx_attendance_emp ON attendance(emp_no);
CREATE INDEX IF NOT EXISTS idx_employees_company ON employees(company);
"""
# Note on `date` staying TEXT: ISO 'yyyy-mm-dd' strings sort and compare
# identically to a real DATE column for everything this app does (range
# filters, MIN/MAX, ORDER BY), and keeping it as text avoids a data
# migration/parsing step during ingestion. The one place this needs a cast
# is the weekly-trend grouping in main.py, which casts to ::date there.


class _ConnAdapter:
    """
    Thin wrapper so call sites can keep writing conn.execute(sql, params)
    -- as they would against sqlite3 -- instead of conn.cursor().execute(...)
    everywhere. Rows come back as psycopg2 RealDictRow, which (like
    sqlite3.Row) supports both row["col"] access and dict(row).
    """

    def __init__(self, conn):
        self.raw = conn  # the underlying psycopg2 connection, for callers
                          # that need it directly (e.g. execute_values in ingest.py)

    def execute(self, sql, params=()):
        cur = self.raw.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute(sql, params)
        return cur

    def executemany(self, sql, params_list):
        if not params_list:
            return
        cur = self.raw.cursor()
        cur.executemany(sql, params_list)
        cur.close()

    def executescript(self, sql):
        cur = self.raw.cursor()
        cur.execute(sql)
        cur.close()


_pool = None


def _get_pool():
    global _pool
    if _pool is None:
        if not DATABASE_URL:
            raise RuntimeError(
                "DATABASE_URL is not set. Point it at your PostgreSQL instance "
                "-- see the backend's README Deployment section for how to "
                "provision one and set it locally or on Railway/Render."
            )
        _pool = ThreadedConnectionPool(1, 10, DATABASE_URL)
    return _pool


def init_db():
    with get_conn() as conn:
        conn.executescript(SCHEMA)


@contextmanager
def get_conn():
    pool = _get_pool()
    conn = pool.getconn()
    try:
        wrapper = _ConnAdapter(conn)
        yield wrapper
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        pool.putconn(conn)
