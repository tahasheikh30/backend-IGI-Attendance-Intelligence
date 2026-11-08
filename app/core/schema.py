"""
The PostgreSQL schema, applied idempotently on every start.

Every statement is safe to re-run against a database that already has it
(``IF NOT EXISTS`` / guarded migrations), which is the only "migration"
mechanism this app has. If the schema ever needs more than additive changes,
move to a real migration tool (Alembic) rather than growing this file.

Notes
-----
* ``attendance.date`` stays TEXT: ISO ``yyyy-mm-dd`` strings sort and compare
  exactly like a DATE for everything the app does (range filters, MIN/MAX,
  ORDER BY) and it avoids a parse step on ingest. The few places that need real
  date arithmetic cast with ``::date``.
* There is no seed row: the first admin is created with
  ``python -m app.cli.bootstrap_admin`` because there is no admin yet to use the
  in-app "create user" panel.
"""

SCHEMA = """
-- Serialise concurrent starts (several workers booting at once) for the length
-- of this transaction so two of them never race on the DDL below.
SELECT pg_advisory_xact_lock(727274);

CREATE TABLE IF NOT EXISTS employees (
    emp_no TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    dept TEXT NOT NULL,
    grade TEXT,
    status TEXT,
    company TEXT
);

-- Databases created before multi-company support get the column here.
ALTER TABLE employees ADD COLUMN IF NOT EXISTS company TEXT;

CREATE TABLE IF NOT EXISTS attendance (
    emp_no TEXT NOT NULL,
    date TEXT NOT NULL,          -- ISO yyyy-mm-dd (kept as text, see module docstring)
    day_name TEXT,
    shift TEXT,
    shift_start TEXT,
    shift_end TEXT,
    time_in TEXT,
    time_out TEXT,
    late_min INTEGER DEFAULT 0,
    early_min INTEGER DEFAULT 0,
    ot_min INTEGER DEFAULT 0,
    code TEXT NOT NULL,          -- P L E M V R H (see app.domain.attendance.AttendanceCode)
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

-- Accounts with role based access:
--   admin   HR staff. Everything: all data, uploads, account management.
--   hod     Head of department for one or more whole companies (user_company_access),
--           including departments added by later uploads.
--   manager Read-only, limited to explicit (company, dept) pairs (user_department_access).
-- A manager or hod without grants is signed in but sees nothing: access is
-- always granted explicitly by an admin, never inferred.
CREATE TABLE IF NOT EXISTS users (
    id SERIAL PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'manager' CHECK (role IN ('admin', 'hod', 'manager')),
    active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TEXT NOT NULL
);

-- Migration: the role CHECK once only allowed 'admin'/'manager'. Widen it to
-- include 'hod', but only when it actually needs widening, so a normal start
-- never takes the exclusive table lock a DROP/ADD CONSTRAINT needs.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'users_role_check'
          AND conrelid = 'users'::regclass
          AND pg_get_constraintdef(oid) LIKE '%hod%'
    ) THEN
        ALTER TABLE users DROP CONSTRAINT IF EXISTS users_role_check;
        ALTER TABLE users ADD CONSTRAINT users_role_check CHECK (role IN ('admin', 'hod', 'manager'));
    END IF;
END $$;

-- Which whole companies an HOD can see every department of.
CREATE TABLE IF NOT EXISTS user_company_access (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    company TEXT NOT NULL,
    PRIMARY KEY (user_id, company)
);
CREATE INDEX IF NOT EXISTS idx_user_company_access_user ON user_company_access(user_id);

-- Which (company, dept) pairs a manager can see. Company is part of the key
-- because department names are not unique across companies.
CREATE TABLE IF NOT EXISTS user_department_access (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    company TEXT NOT NULL DEFAULT '',
    dept TEXT NOT NULL,
    PRIMARY KEY (user_id, company, dept)
);
CREATE INDEX IF NOT EXISTS idx_user_dept_access_user ON user_department_access(user_id);

-- Each person's own settings (which notifications they want, which page and period to open on, how dense the
-- tables are). One document per account, validated by app.domain.preferences before it is written, and removed
-- with the account. They only change how the app looks and what it announces, never what someone is allowed to see.
CREATE TABLE IF NOT EXISTS user_preferences (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    prefs JSONB NOT NULL,
    updated_at TEXT NOT NULL
);

-- Who did what: sign-ins, account changes and uploads. Append only and tamper evident: every entry stores
-- the hash of the previous one (prev_hash) and its own (row_hash), so changing, removing or inserting a past
-- entry breaks the chain from that point on (GET /api/audit/verify reports it). Entries hold ids and outcomes,
-- never a password, a password hash or an employee's attendance. actor_id has no foreign key on purpose:
-- the record must outlive the account it describes.
CREATE TABLE IF NOT EXISTS audit_log (
    id BIGSERIAL PRIMARY KEY,
    at TEXT NOT NULL,
    actor_id INTEGER,
    actor_name TEXT,
    action TEXT NOT NULL,
    target_type TEXT,
    target_id TEXT,
    detail TEXT,
    request_id TEXT,
    ip TEXT,
    prev_hash TEXT NOT NULL,
    row_hash TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_action ON audit_log(action, id DESC);
CREATE INDEX IF NOT EXISTS idx_audit_actor ON audit_log(actor_id, id DESC);

CREATE OR REPLACE FUNCTION audit_log_append_only() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
    RAISE EXCEPTION 'audit_log is append only';
END;
$fn$;
DROP TRIGGER IF EXISTS audit_log_no_change ON audit_log;
CREATE TRIGGER audit_log_no_change BEFORE UPDATE OR DELETE ON audit_log
    FOR EACH ROW EXECUTE FUNCTION audit_log_append_only();
DROP TRIGGER IF EXISTS audit_log_no_truncate ON audit_log;
CREATE TRIGGER audit_log_no_truncate BEFORE TRUNCATE ON audit_log
    FOR EACH STATEMENT EXECUTE FUNCTION audit_log_append_only();
"""
