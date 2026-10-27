"""The storage layer: the schema, its constraints and migrations, and the connection helpers."""
import psycopg2
import pytest

import db
from tests import fixtures as fx


def q(sql, params=()):
    with db.get_conn() as conn:
        return conn.execute(sql, params).fetchall()


def tables():
    return {r["tablename"] for r in q("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")}


def columns(table):
    return {r["column_name"] for r in q(
        "SELECT column_name FROM information_schema.columns WHERE table_name = %s", (table,))}


class TestSchema:
    def test_every_table_exists(self, storage):
        assert {"employees", "attendance", "upload_batches", "users", "user_company_access",
                "user_department_access"} <= tables()

    def test_the_columns_of_each_table(self, storage):
        assert columns("employees") == {"emp_no", "name", "dept", "grade", "status", "company"}
        assert columns("attendance") == {"emp_no", "date", "day_name", "shift", "shift_start", "shift_end", "time_in",
                                         "time_out", "late_min", "early_min", "ot_min", "code", "remarks",
                                         "upload_batch_id"}
        assert columns("upload_batches") == {"id", "filename", "uploaded_at", "period_start", "period_end",
                                             "row_count", "employee_count"}
        assert columns("users") == {"id", "username", "name", "password_hash", "role", "active", "created_at"}
        assert columns("user_company_access") == {"user_id", "company"}
        assert columns("user_department_access") == {"user_id", "company", "dept"}

    def test_the_indexes_the_queries_rely_on(self, storage):
        names = {r["indexname"] for r in q("SELECT indexname FROM pg_indexes WHERE schemaname = 'public'")}
        assert {"idx_attendance_date", "idx_attendance_emp", "idx_employees_company",
                "idx_user_company_access_user", "idx_user_dept_access_user"} <= names

    def test_init_db_can_run_again_and_again(self, storage):
        fx.add_employee(storage, "E1", "Ali", "IT")
        db.init_db()
        db.init_db()
        assert q("SELECT COUNT(*) AS n FROM employees")[0]["n"] == 1

    def test_no_account_is_seeded(self, storage):
        assert q("SELECT COUNT(*) AS n FROM users")[0]["n"] == 0


class TestConstraints:
    def test_an_employee_number_is_unique(self, storage):
        fx.add_employee(storage, "E1", "Ali", "IT")
        with pytest.raises(psycopg2.errors.UniqueViolation):
            fx.add_employee(storage, "E1", "Someone Else", "HR")

    def test_an_employee_needs_a_name_and_a_department(self, storage):
        with pytest.raises(psycopg2.errors.NotNullViolation):
            fx.add_employee(storage, "E1", None, "IT")
        with pytest.raises(psycopg2.errors.NotNullViolation):
            fx.add_employee(storage, "E2", "Ali", None)

    def test_an_employee_may_have_no_company_grade_or_status(self, storage):
        with db.get_conn() as conn:
            conn.execute("INSERT INTO employees (emp_no, name, dept) VALUES ('E1', 'Ali', 'IT')")
        e = q("SELECT * FROM employees")[0]
        assert e["company"] is None and e["grade"] is None and e["status"] is None

    def test_one_row_per_employee_per_day(self, storage):
        fx.add_employee(storage, "E1", "Ali", "IT")
        fx.add_day(storage, "E1", "2026-08-20")
        with pytest.raises(psycopg2.errors.UniqueViolation):
            fx.add_day(storage, "E1", "2026-08-20")
        fx.add_day(storage, "E1", "2026-08-21")           # another day is fine

    def test_a_day_needs_a_code(self, storage):
        with pytest.raises(psycopg2.errors.NotNullViolation):
            with db.get_conn() as conn:
                conn.execute("INSERT INTO attendance (emp_no, date, code) VALUES ('E1', '2026-08-20', NULL)")

    def test_minutes_default_to_zero(self, storage):
        with db.get_conn() as conn:
            conn.execute("INSERT INTO attendance (emp_no, date, code) VALUES ('E1', '2026-08-20', 'P')")
        r = q("SELECT * FROM attendance")[0]
        assert (r["late_min"], r["early_min"], r["ot_min"]) == (0, 0, 0)

    @pytest.mark.parametrize("role", ["admin", "hod", "manager"])
    def test_the_three_roles_are_accepted(self, storage, role):
        fx.add_user(storage, f"u-{role}", role)
        assert q("SELECT role FROM users")[0]["role"] == role

    @pytest.mark.parametrize("role", ["superuser", "Admin", "", "viewer"])
    def test_any_other_role_is_refused(self, storage, role):
        with pytest.raises(psycopg2.errors.CheckViolation):
            fx.add_user(storage, "bad", role)

    def test_a_username_is_unique(self, storage):
        fx.add_user(storage, "same")
        with pytest.raises(psycopg2.errors.UniqueViolation):
            fx.add_user(storage, "same")

    def test_a_new_account_is_active_and_a_manager_unless_told_otherwise(self, storage):
        with db.get_conn() as conn:
            conn.execute("INSERT INTO users (username, name, password_hash, created_at) VALUES ('u', 'U', 'x', 't')")
        u = q("SELECT * FROM users")[0]
        assert u["active"] is True and u["role"] == "manager"

    def test_deleting_an_account_removes_its_grants(self, storage):
        u = fx.add_user(storage, "m", "manager", departments=[("IGI General", "Finance")])
        h = fx.add_user(storage, "h", "hod", companies=["IGI Life"])
        with db.get_conn() as conn:
            conn.execute("DELETE FROM users WHERE id = %s", (u["id"],))
            conn.execute("DELETE FROM users WHERE id = %s", (h["id"],))
        assert q("SELECT COUNT(*) AS n FROM user_department_access")[0]["n"] == 0
        assert q("SELECT COUNT(*) AS n FROM user_company_access")[0]["n"] == 0

    def test_a_grant_needs_an_existing_account(self, storage):
        with pytest.raises(psycopg2.errors.ForeignKeyViolation):
            with db.get_conn() as conn:
                conn.execute("INSERT INTO user_company_access (user_id, company) VALUES (999, 'X')")
        with pytest.raises(psycopg2.errors.ForeignKeyViolation):
            with db.get_conn() as conn:
                conn.execute("INSERT INTO user_department_access (user_id, company, dept) VALUES (999, 'X', 'Y')")

    def test_a_grant_cannot_be_repeated(self, storage):
        u = fx.add_user(storage, "m", "manager", departments=[("IGI General", "Finance")])
        with pytest.raises(psycopg2.errors.UniqueViolation):
            with db.get_conn() as conn:
                conn.execute("INSERT INTO user_department_access (user_id, company, dept) VALUES (%s, 'IGI General', 'Finance')", (u["id"],))

    def test_the_same_department_name_can_be_granted_in_two_companies(self, storage):
        u = fx.add_user(storage, "m", "manager", departments=[("IGI General", "Finance"), ("IGI Life", "Finance")])
        assert q("SELECT COUNT(*) AS n FROM user_department_access WHERE user_id = %s", (u["id"],))[0]["n"] == 2

    def test_a_department_grant_company_defaults_to_empty(self, storage):
        u = fx.add_user(storage, "m")
        with db.get_conn() as conn:
            conn.execute("INSERT INTO user_department_access (user_id, dept) VALUES (%s, 'Ops')", (u["id"],))
        assert q("SELECT company FROM user_department_access")[0]["company"] == ""

    def test_deleting_an_upload_batch_row_does_not_touch_attendance_by_itself(self, storage):
        bid = fx.add_batch(storage)
        fx.add_employee(storage, "E1", "Ali", "IT")
        fx.add_day(storage, "E1", "2026-08-20", batch=bid)
        with db.get_conn() as conn:
            conn.execute("DELETE FROM upload_batches WHERE id = %s", (bid,))
        assert q("SELECT COUNT(*) AS n FROM attendance")[0]["n"] == 1


class TestMigrations:
    def test_a_database_made_before_hod_existed_is_widened_on_the_next_start(self, storage):
        with db.get_conn() as conn:
            conn.execute("ALTER TABLE users DROP CONSTRAINT users_role_check")
            conn.execute("ALTER TABLE users ADD CONSTRAINT users_role_check CHECK (role IN ('admin', 'manager'))")
        with pytest.raises(psycopg2.errors.CheckViolation):
            fx.add_user(storage, "h", "hod")
        db.init_db()
        fx.add_user(storage, "h", "hod")
        assert q("SELECT role FROM users")[0]["role"] == "hod"

    def test_a_database_made_before_companies_existed_gets_the_column(self, storage):
        fx.add_employee(storage, "E1", "Ali", "IT", company="X")
        with db.get_conn() as conn:
            conn.execute("ALTER TABLE employees DROP COLUMN company")
        assert "company" not in columns("employees")
        db.init_db()
        assert "company" in columns("employees")
        assert q("SELECT company FROM employees")[0]["company"] is None
        names = {r["indexname"] for r in q("SELECT indexname FROM pg_indexes WHERE schemaname = 'public'")}
        assert "idx_employees_company" in names

    def test_the_migration_leaves_existing_data_alone(self, storage):
        fx.add_user(storage, "m", "manager", departments=[("A", "B")])
        fx.add_employee(storage, "E1", "Ali", "IT")
        db.init_db()
        assert q("SELECT COUNT(*) AS n FROM users")[0]["n"] == 1
        assert q("SELECT COUNT(*) AS n FROM user_department_access")[0]["n"] == 1
        assert q("SELECT COUNT(*) AS n FROM employees")[0]["n"] == 1


class TestConnections:
    def test_a_successful_block_is_committed(self, storage):
        with db.get_conn() as conn:
            conn.execute("INSERT INTO employees (emp_no, name, dept) VALUES ('E1', 'Ali', 'IT')")
        assert q("SELECT COUNT(*) AS n FROM employees")[0]["n"] == 1

    def test_a_failed_block_is_rolled_back_and_the_error_propagates(self, storage):
        with pytest.raises(RuntimeError, match="boom"):
            with db.get_conn() as conn:
                conn.execute("INSERT INTO employees (emp_no, name, dept) VALUES ('E1', 'Ali', 'IT')")
                raise RuntimeError("boom")
        assert q("SELECT COUNT(*) AS n FROM employees")[0]["n"] == 0

    def test_a_database_error_rolls_back_the_whole_block(self, storage):
        with pytest.raises(psycopg2.Error):
            with db.get_conn() as conn:
                conn.execute("INSERT INTO employees (emp_no, name, dept) VALUES ('E1', 'Ali', 'IT')")
                conn.execute("INSERT INTO employees (emp_no, name, dept) VALUES ('E1', 'Dup', 'IT')")
        assert q("SELECT COUNT(*) AS n FROM employees")[0]["n"] == 0

    def test_the_connection_goes_back_to_the_pool_after_success_and_after_failure(self, storage):
        pool = db._get_pool()
        before = len(pool._used)
        with db.get_conn() as conn:
            conn.execute("SELECT 1")
        with pytest.raises(ValueError):
            with db.get_conn() as conn:
                raise ValueError("x")
        assert len(pool._used) == before

    def test_the_pool_survives_far_more_requests_than_it_has_connections(self, storage):
        for _ in range(60):
            assert q("SELECT 1 AS one")[0]["one"] == 1

    def test_the_pool_is_created_once(self, storage):
        assert db._get_pool() is db._get_pool()

    def test_a_missing_database_url_is_explained(self, monkeypatch):
        monkeypatch.setattr(db, "_pool", None)
        monkeypatch.setattr(db, "DATABASE_URL", None)
        with pytest.raises(RuntimeError, match="DATABASE_URL is not set"):
            db._get_pool()

    def test_rows_support_access_by_name_and_conversion_to_a_dict(self, storage):
        fx.add_employee(storage, "E1", "Ali", "IT")
        r = q("SELECT emp_no, name FROM employees")[0]
        assert r["name"] == "Ali" and dict(r) == {"emp_no": "E1", "name": "Ali"}


class TestAdapter:
    def test_execute_returns_a_cursor_that_can_fetch_one_or_all(self, storage):
        fx.add_employee(storage, "E1", "Ali", "IT")
        fx.add_employee(storage, "E2", "Sara", "IT")
        with db.get_conn() as conn:
            cur = conn.execute("SELECT emp_no FROM employees ORDER BY emp_no")
            assert cur.fetchone()["emp_no"] == "E1"
            assert [r["emp_no"] for r in cur.fetchall()] == ["E2"]

    def test_execute_reports_how_many_rows_a_statement_touched(self, storage):
        fx.add_employee(storage, "E1", "Ali", "IT")
        with db.get_conn() as conn:
            cur = conn.execute("DELETE FROM employees WHERE emp_no = %s", ("E1",))
            assert cur.rowcount == 1
            assert conn.execute("DELETE FROM employees WHERE emp_no = %s", ("E1",)).rowcount == 0

    def test_values_are_passed_as_parameters_not_pasted_into_the_sql(self, storage):
        evil = "x'; DROP TABLE employees; --"
        fx.add_employee(storage, "E1", evil, "IT")
        assert q("SELECT name FROM employees WHERE name = %s", (evil,))[0]["name"] == evil
        assert "employees" in tables()

    def test_executemany_inserts_every_row(self, storage):
        with db.get_conn() as conn:
            conn.executemany("INSERT INTO employees (emp_no, name, dept) VALUES (%s,%s,%s)",
                             [("A", "A", "X"), ("B", "B", "X"), ("C", "C", "Y")])
        assert q("SELECT COUNT(*) AS n FROM employees")[0]["n"] == 3

    def test_executemany_with_nothing_to_do_is_a_no_op(self, storage):
        with db.get_conn() as conn:
            assert conn.executemany("INSERT INTO employees (emp_no, name, dept) VALUES (%s,%s,%s)", []) is None
        assert q("SELECT COUNT(*) AS n FROM employees")[0]["n"] == 0

    def test_executescript_runs_several_statements(self, storage):
        with db.get_conn() as conn:
            conn.executescript("INSERT INTO employees (emp_no, name, dept) VALUES ('A','A','X'); "
                               "INSERT INTO employees (emp_no, name, dept) VALUES ('B','B','X');")
        assert q("SELECT COUNT(*) AS n FROM employees")[0]["n"] == 2

    def test_the_raw_connection_is_available_for_bulk_helpers(self, storage):
        with db.get_conn() as conn:
            assert conn.raw is not None and not conn.raw.closed


def test_the_retention_period_is_a_year():
    assert db.RETENTION_DAYS == 365
