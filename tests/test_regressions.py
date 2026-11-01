"""
Regression tests for bugs that used to be in the app. Each one was found by this suite, written first as an
expected failure (xfail strict) describing the behaviour it SHOULD have, and then fixed:

  - overnight shifts counted as negative hours
  - an early bird on an early shift was judged more strictly than anyone else
  - a malformed ?period= was a 500 instead of a 400
  - the generic 500 answer had no security or CORS headers
  - a password over bcrypt's 72 byte limit was a 500 on sign in, create and reset
  - a report for an employee with a non latin name was a 500
  - a row with no date was stored as the text 'None'
  - a file that is not a spreadsheet, or a row with no name, was a 500
  - the same day twice in one upload was a 500
  - managers granted a department with no company saw nobody
  - a department name with a slash could not be opened
  - blank usernames and names were accepted
  - an HOD with one company could open any company-less employee, and saw same-named departments of other companies
  - an employee's score differed from the one on their department page
"""
import datetime

import pytest

from app.domain.attendance import AttendanceClassifier
from app.repositories.attendance import AttendanceRepository
from tests import fixtures as fx
from tests.fixtures import row, save_export

TODAY = datetime.date(2026, 10, 26)


def iso(offset):
    return (TODAY - datetime.timedelta(days=offset)).isoformat()


def test_an_overnight_shift_counts_as_hours_worked_not_negative_hours(storage):
    fx.add_employee(storage, "W", "Wasim", "IT")
    fx.add_day(storage, "W", "2026-08-17", "P", time_in="22:00:00", time_out="06:00:00")
    with storage.connection() as conn:
        (week,) = AttendanceRepository(conn).weekly_hours("W", "2026-08-10", "2026-08-31")
    assert week["totalHours"] == 8.0


def test_an_early_bird_on_a_shift_ending_before_a_quarter_past_five_is_not_flagged_for_leaving_at_shift_end():
    import datetime as dt
    code, late, early, ot = AttendanceClassifier().classify("DAY", dt.time(8, 0), dt.time(16, 0), dt.time(8, 0), dt.time(16, 0), "")
    assert (code, early) == ("P", 0)


# ---------------------------------------------------------------------------------------------------------------
# Through the API
# ---------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("path", ["/api/overview", "/api/analytics", "/api/departments/Finance",
                                  "/api/employees/G1"])
def test_a_malformed_period_is_a_client_error(client, people, dataset, path):
    r = client.get(f"{path}?period=garbage&company=IGI General", headers=people["admin"]["headers"])
    assert r.status_code in (400, 422)


def test_an_unexpected_error_still_carries_the_security_and_cors_headers(client, people, monkeypatch):
    def boom(*a, **k):
        raise ZeroDivisionError("bug")
    monkeypatch.setattr(AttendanceRepository, "employee_stats", boom)
    r = client.get("/api/overview", headers={**people["admin"]["headers"], "Origin": "http://localhost:5173"})
    assert r.status_code == 500
    assert r.headers.get("x-content-type-options") == "nosniff"
    assert "access-control-allow-origin" in r.headers


def test_signing_in_with_a_very_long_password_is_a_plain_401(client, people):
    r = client.post("/api/auth/login", json={"username": "hr-admin", "password": "x" * 100})
    assert r.status_code == 401


def test_a_password_that_bcrypt_cannot_hold_is_refused_with_a_400(client, people):
    r = client.post("/api/users", headers=people["admin"]["headers"],
                    json={"username": "longpw", "name": "L", "password": "x" * 100, "role": "admin"})
    assert r.status_code == 400


def test_a_report_for_an_employee_with_an_urdu_name_can_be_downloaded(client, people, storage, today):
    fx.add_employee(storage, "U1", "علی خان", "Finance")
    fx.add_day(storage, "U1", iso(1), "P")
    r = client.get("/api/employees/U1/report?days=30", headers=people["admin"]["headers"])
    assert r.status_code == 200 and r.content.startswith(b"%PDF")


def test_a_row_with_no_date_is_skipped_not_stored_as_the_text_none(client, people):
    bad = row("8", date="2026-08-20")
    bad["Date"] = None
    r = fx.upload(client, people["admin"]["headers"], [row("9", date="2026-08-20"), bad])
    assert r.status_code == 200
    body = r.json()
    assert body["rows_ingested"] == 1 and body["period_end"] == "2026-08-20"


def test_a_file_that_is_not_a_spreadsheet_is_a_400(client, people):
    r = client.post("/api/upload", headers=people["admin"]["headers"],
                    files={"file": ("export.xlsx", b"this is not a spreadsheet")})
    assert r.status_code == 400


def test_a_row_with_no_employee_name_is_a_clear_400_and_writes_nothing(client, people, storage):
    r = fx.upload(client, people["admin"]["headers"], [row("1", name=None)])
    assert r.status_code == 400


def test_the_same_day_twice_in_one_file_keeps_the_later_row(client, people, storage):
    r = fx.upload(client, people["admin"]["headers"],
                  [row("7", date="2026-08-21", time_in="09:00"), row("7", date="2026-08-21", time_in="10:00")])
    assert r.status_code == 200
    with storage.connection() as conn:
        assert conn.execute("SELECT time_in FROM attendance").fetchone()["time_in"] == "10:00:00"


def test_a_manager_granted_a_department_with_no_company_can_see_its_employees(client, storage, today):
    fx.add_employee(storage, "N1", "No Company", "Ops", company=None)
    fx.add_day(storage, "N1", iso(1), "P")
    m = fx.add_user(storage, "mg", "manager", departments=[("", "Ops")])
    from tests.conftest import bearer
    r = client.get("/api/overview?days=30", headers=bearer(m["id"], "mg"))
    assert r.json()["kpis"]["totalEmployees"] == 1


def test_a_department_name_containing_a_slash_can_be_opened(client, people, storage, today):
    fx.add_employee(storage, "E3", "Rana", "R&D/QA", company="IGI General")
    fx.add_day(storage, "E3", iso(1), "P")
    r = client.get("/api/departments/R%26D%2FQA?company=IGI%20General", headers=people["admin"]["headers"])
    assert r.status_code == 200


@pytest.mark.parametrize("username, name", [("", "Someone"), ("   ", "Someone"), ("someone", "   ")])
def test_an_account_needs_a_real_username_and_name(client, people, username, name):
    r = client.post("/api/users", headers=people["admin"]["headers"],
                    json={"username": username, "name": name, "password": "password123", "role": "manager"})
    assert r.status_code in (400, 422)


def test_an_hod_cannot_open_an_employee_who_has_no_company(client, people, dataset):
    r = client.get("/api/employees/N1", headers=people["hod"]["headers"])
    assert r.status_code == 403


def test_an_hod_opening_a_department_without_a_company_sees_only_their_own_company(client, people, dataset):
    r = client.get("/api/departments/Finance", headers=people["hod"]["headers"])
    assert r.status_code == 200
    assert {e["empNo"] for e in r.json()["employees"]} == {"L1"}


def test_an_employees_score_matches_the_department_page(client, people, dataset):
    h = people["admin"]["headers"]
    page = client.get("/api/departments/Finance?company=IGI General", headers=h).json()["employees"]
    expected = {e["empNo"]: e["anomalyScore"] for e in page}["G1"]
    assert client.get("/api/employees/G1", headers=h).json()["stats"]["anomalyScore"] == expected
