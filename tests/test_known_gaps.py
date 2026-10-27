"""
Behaviour that is wrong today, written as the behaviour it SHOULD have. Each test is marked
xfail(strict=True): the suite stays green while the gap exists, and the moment someone fixes it the test turns
into an unexpected pass and fails the run, which is the reminder to delete the marker (and move the test next to
its siblings). Nothing in the rest of the suite depends on any of these being broken.
"""
import datetime

import pytest

import analytics_core as ac
import ingest
from tests import fixtures as fx
from tests.fixtures import row, save_export

TODAY = datetime.date(2026, 10, 26)


def gap(reason):
    return pytest.mark.xfail(strict=True, reason=reason)


def iso(offset):
    return (TODAY - datetime.timedelta(days=offset)).isoformat()


@gap("WEEKLY_HOURS_SQL adds INTERVAL '24 hours' to a time value, which wraps around modulo 24h, so an overnight "
     "shift (22:00 to 06:00) comes out as -16 hours instead of 8")
def test_an_overnight_shift_counts_as_hours_worked_not_negative_hours(storage):
    fx.add_employee(storage, "W", "Wasim", "IT")
    fx.add_day(storage, "W", "2026-08-17", "P", time_in="22:00:00", time_out="06:00:00")
    (week,) = ac.employee_weekly_hours("W", "2026-08-10", "2026-08-31")
    assert week["totalHours"] == 8.0


@gap("_early_cutoff gives an early bird 17:15 even when the shift itself ends earlier, which makes the early "
     "bird rule stricter than the normal rule, not looser as the policy says")
def test_an_early_bird_on_a_shift_ending_before_a_quarter_past_five_is_not_flagged_for_leaving_at_shift_end():
    import datetime as dt
    code, late, early, ot = ingest._classify("DAY", dt.time(8, 0), dt.time(16, 0), dt.time(8, 0), dt.time(16, 0), "")
    assert (code, early) == ("P", 0)


# ---------------------------------------------------------------------------------------------------------------
# Through the API
# ---------------------------------------------------------------------------------------------------------------
import analytics_core  # noqa: E402


@gap("resolve_window raises ValueError for a malformed period and nothing catches it, so the caller gets a generic 500")
@pytest.mark.parametrize("path", ["/api/overview", "/api/analytics", "/api/departments/Finance",
                                  "/api/employees/G1"])
def test_a_malformed_period_is_a_client_error(client, people, dataset, path):
    r = client.get(f"{path}?period=garbage&company=IGI General", headers=people["admin"]["headers"])
    assert r.status_code in (400, 422)


@gap("the catch-all 500 handler is run by Starlette's outermost middleware, so its response skips the security "
     "headers and the CORS headers: a browser reports a network error instead of reading the message")
def test_an_unexpected_error_still_carries_the_security_and_cors_headers(client, people, monkeypatch):
    def boom(*a, **k):
        raise ZeroDivisionError("bug")
    monkeypatch.setattr(analytics_core, "employee_rows", boom)
    r = client.get("/api/overview", headers={**people["admin"]["headers"], "Origin": "http://localhost:5173"})
    assert r.status_code == 500
    assert r.headers.get("x-content-type-options") == "nosniff"
    assert "access-control-allow-origin" in r.headers


@gap("bcrypt 5 raises ValueError for a password over 72 bytes and nothing catches it, so signing in with a long "
     "password is a 500 instead of a 401")
def test_signing_in_with_a_very_long_password_is_a_plain_401(client, people):
    r = client.post("/api/auth/login", json={"username": "hr-admin", "password": "x" * 100})
    assert r.status_code == 401


@gap("same cause: creating or resetting a password longer than 72 bytes is a 500, not a 400")
def test_a_password_that_bcrypt_cannot_hold_is_refused_with_a_400(client, people):
    r = client.post("/api/users", headers=people["admin"]["headers"],
                    json={"username": "longpw", "name": "L", "password": "x" * 100, "role": "admin"})
    assert r.status_code == 400


@gap("the report's file name keeps every letter str.isalnum() accepts, including Arabic script, and a header value "
     "that is not latin-1 cannot be encoded, so a report for an employee with an Urdu name is a 500")
def test_a_report_for_an_employee_with_an_urdu_name_can_be_downloaded(client, people, storage, today):
    fx.add_employee(storage, "U1", "علی خان", "Finance")
    fx.add_day(storage, "U1", iso(1), "P")
    r = client.get("/api/employees/U1/report?days=30", headers=people["admin"]["headers"])
    assert r.status_code == 200 and r.content.startswith(b"%PDF")


@gap("a row whose Date cell is empty is stored with the date text 'None', and 'None' sorts after every real date, "
     "so it becomes the period_end of the upload")
def test_a_row_with_no_date_is_skipped_not_stored_as_the_text_none(client, people):
    bad = row("8", date="2026-08-20")
    bad["Date"] = None
    r = fx.upload(client, people["admin"]["headers"], [row("9", date="2026-08-20"), bad])
    assert r.status_code == 200
    body = r.json()
    assert body["rows_ingested"] == 1 and body["period_end"] == "2026-08-20"


@gap("an upload that is not a spreadsheet raises BadZipFile, which is not a ValueError, so it is a 500")
def test_a_file_that_is_not_a_spreadsheet_is_a_400(client, people):
    r = client.post("/api/upload", headers=people["admin"]["headers"],
                    files={"file": ("export.xlsx", b"this is not a spreadsheet")})
    assert r.status_code == 400


@gap("a row with no employee name violates NOT NULL and fails the whole upload with a 500")
def test_a_row_with_no_employee_name_is_a_clear_400_and_writes_nothing(client, people, storage):
    r = fx.upload(client, people["admin"]["headers"], [row("1", name=None)])
    assert r.status_code == 400


@gap("two rows for the same employee and day in one file make INSERT ... ON CONFLICT DO UPDATE touch a row twice, "
     "which PostgreSQL refuses, so the whole upload is a 500")
def test_the_same_day_twice_in_one_file_keeps_the_later_row(client, people, storage):
    r = fx.upload(client, people["admin"]["headers"],
                  [row("7", date="2026-08-21", time_in="09:00"), row("7", date="2026-08-21", time_in="10:00")])
    assert r.status_code == 200
    with storage.get_conn() as conn:
        assert conn.execute("SELECT time_in FROM attendance").fetchone()["time_in"] == "10:00:00"


@gap("employees without a company are stored with NULL, but a grant for them is stored as '' and the scope query "
     "compares company = '', which is never true for NULL, so such a manager sees nobody")
def test_a_manager_granted_a_department_with_no_company_can_see_its_employees(client, storage, today):
    fx.add_employee(storage, "N1", "No Company", "Ops", company=None)
    fx.add_day(storage, "N1", iso(1), "P")
    m = fx.add_user(storage, "mg", "manager", departments=[("", "Ops")])
    from tests.conftest import bearer
    r = client.get("/api/overview?days=30", headers=bearer(m["id"], "mg"))
    assert r.json()["kpis"]["totalEmployees"] == 1


@gap("the department is a path segment and a slash inside it is decoded before routing, so a department such as "
     "'R&D/QA' can never be opened")
def test_a_department_name_containing_a_slash_can_be_opened(client, people, storage, today):
    fx.add_employee(storage, "E3", "Rana", "R&D/QA", company="IGI General")
    fx.add_day(storage, "E3", iso(1), "P")
    r = client.get("/api/departments/R%26D%2FQA?company=IGI%20General", headers=people["admin"]["headers"])
    assert r.status_code == 200


@gap("create_user does not validate the username or display name, so blank ones are accepted")
@pytest.mark.parametrize("username, name", [("", "Someone"), ("   ", "Someone"), ("someone", "   ")])
def test_an_account_needs_a_real_username_and_name(client, people, username, name):
    r = client.post("/api/users", headers=people["admin"]["headers"],
                    json={"username": username, "name": name, "password": "password123", "role": "manager"})
    assert r.status_code in (400, 422)


@gap("assert_department_access lets an HOD holding a single company omit the company, and it then passes for ANY "
     "employee (including one in another company's pool or with no company), because the check only counts grants")
def test_an_hod_cannot_open_an_employee_who_has_no_company(client, people, dataset):
    r = client.get("/api/employees/N1", headers=people["hod"]["headers"])
    assert r.status_code == 403


@gap("without ?company= the department query is not narrowed, so a single company HOD opening 'Finance' also gets "
     "the same named department of the other company")
def test_an_hod_opening_a_department_without_a_company_sees_only_their_own_company(client, people, dataset):
    r = client.get("/api/departments/Finance", headers=people["hod"]["headers"])
    assert r.status_code == 200
    assert {e["empNo"] for e in r.json()["employees"]} == {"L1"}


@gap("employee detail scores the employee against everyone in the same department NAME across companies, so the "
     "anomalyScore differs from the one the company scoped department page shows for the same person")
def test_an_employees_score_matches_the_department_page(client, people, dataset):
    h = people["admin"]["headers"]
    page = client.get("/api/departments/Finance?company=IGI General", headers=h).json()["employees"]
    expected = {e["empNo"]: e["anomalyScore"] for e in page}["G1"]
    assert client.get("/api/employees/G1", headers=h).json()["stats"]["anomalyScore"] == expected
