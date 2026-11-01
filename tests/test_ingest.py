"""
Loading a spreadsheet into PostgreSQL: one (emp_no, date) row per day, upserted so that re-uploading a period
updates it in place and new dates are appended, plus the upload log entry that goes with every file.
"""
import datetime

import pytest

from app.core.clock import FixedClock
from app.repositories.unit_of_work import UnitOfWork
from app.services.ingest import AttendanceExportParser, IngestService
from tests import fixtures as fx
from tests.fixtures import row, save_export

_DB = None


@pytest.fixture(autouse=True)
def _bind(storage):
    global _DB
    _DB = storage


def ingest_file(path, filename):
    service = IngestService(lambda: UnitOfWork(_DB), AttendanceExportParser(), FixedClock("2026-10-26"))
    return service.ingest_file(path, filename)


def q(db, sql, params=()):
    with db.connection() as conn:
        return conn.execute(sql, params).fetchall()


def load(db, tmp_path, rows, name="export.xlsx", headers=None):
    return ingest_file(save_export(tmp_path, rows, name, headers), name)


class TestSummary:
    def test_reports_what_was_loaded(self, storage, tmp_path):
        rows = [row("1001", date="2026-08-20"), row("1001", date="2026-08-21"), row("1002", "Sara", date="2026-08-22")]
        out = load(storage, tmp_path, rows, "august.xlsx")
        assert out == {"batch_id": 1, "filename": "august.xlsx", "rows_ingested": 3, "employees_seen": 2,
                       "period_start": "2026-08-20", "period_end": "2026-08-22"}

    def test_writes_one_log_entry_per_upload(self, storage, tmp_path):
        load(storage, tmp_path, [row(date="2026-08-20")], "a.xlsx")
        load(storage, tmp_path, [row(date="2026-08-21")], "b.xlsx")
        batches = q(storage, "SELECT * FROM upload_batches ORDER BY id")
        assert [b["filename"] for b in batches] == ["a.xlsx", "b.xlsx"]
        assert batches[0]["row_count"] == 1 and batches[0]["employee_count"] == 1
        assert batches[0]["period_start"] == batches[0]["period_end"] == "2026-08-20"
        datetime.datetime.fromisoformat(batches[0]["uploaded_at"])        # an ISO timestamp

    def test_the_period_is_the_earliest_and_latest_date_in_the_file(self, storage, tmp_path):
        rows = [row(date="2026-08-25"), row(date="2026-08-19"), row(date="2026-09-02")]
        out = load(storage, tmp_path, rows)
        assert (out["period_start"], out["period_end"]) == ("2026-08-19", "2026-09-02")

    def test_a_file_with_only_a_header_is_logged_with_nothing_loaded(self, storage, tmp_path):
        out = load(storage, tmp_path, [])
        assert out["rows_ingested"] == 0 and out["employees_seen"] == 0
        assert out["period_start"] is None and out["period_end"] is None
        assert q(storage, "SELECT COUNT(*) AS n FROM attendance")[0]["n"] == 0
        assert q(storage, "SELECT COUNT(*) AS n FROM upload_batches")[0]["n"] == 1


class TestRows:
    def test_a_day_is_stored_with_its_classification_and_clock_values(self, storage, tmp_path):
        load(storage, tmp_path, [row("1001", date="2026-08-20", time_in="09:30", time_out="19:00", remarks="  note  ")])
        r = q(storage, "SELECT * FROM attendance")[0]
        assert r["emp_no"] == "1001" and r["date"] == "2026-08-20" and r["day_name"] == "Thursday"
        assert r["shift"] == "DAY" and r["shift_start"] == "09:00" and r["shift_end"] == "17:30"
        assert r["time_in"] == "09:30:00" and r["time_out"] == "19:00:00"
        assert (r["late_min"], r["early_min"], r["ot_min"], r["code"]) == (15, 0, 90, "L")
        assert r["remarks"] == "note"
        assert r["upload_batch_id"] == 1

    def test_every_code_is_produced_from_the_remarks_and_clock(self, storage, tmp_path):
        rows = [
            row("1", date="2026-08-20"),                                                    # P
            row("2", date="2026-08-20", time_in="09:30"),                                   # L
            row("3", date="2026-08-20", time_in="09:12", time_out="17:00"),                 # E
            row("4", date="2026-08-20", remarks="Missing In Punch", time_in=None),          # M
            row("5", date="2026-08-20", remarks="Annual Leave", time_in=None, time_out=None),   # V
            row("6", date="2026-08-20", shift="OFF", time_in=None, time_out=None),          # R
            row("7", date="2026-08-20", remarks="Public Holiday", time_in=None, time_out=None),  # H
        ]
        load(storage, tmp_path, rows)
        codes = {r["emp_no"]: r["code"] for r in q(storage, "SELECT emp_no, code FROM attendance")}
        assert codes == {"1": "P", "2": "L", "3": "E", "4": "M", "5": "V", "6": "R", "7": "H"}

    def test_a_day_without_punches_stores_null_clock_values(self, storage, tmp_path):
        load(storage, tmp_path, [row(remarks="Rest Day", shift="OFF", time_in=None, time_out=None, start=None, end=None)])
        r = q(storage, "SELECT * FROM attendance")[0]
        assert r["time_in"] is None and r["time_out"] is None
        assert r["shift_start"] is None and r["shift_end"] is None

    def test_a_clock_cell_that_is_text_instead_of_a_time_is_stored_as_no_punch(self, storage, tmp_path):
        load(storage, tmp_path, [row(time_in="N/A", time_out="--")])
        r = q(storage, "SELECT * FROM attendance")[0]
        assert r["time_in"] is None and r["time_out"] is None and r["code"] == "P"

    def test_blank_remarks_are_stored_as_an_empty_string(self, storage, tmp_path):
        load(storage, tmp_path, [row(remarks=None)])
        assert q(storage, "SELECT remarks FROM attendance")[0]["remarks"] == ""

    def test_a_date_that_is_text_is_kept_as_it_is(self, storage, tmp_path):
        load(storage, tmp_path, [row(date="2026-08-20")])
        r = row(date="2026-08-21")
        r["Date"] = "2026-08-21"          # a text cell, not a date cell
        load(storage, tmp_path, [r], "b.xlsx")
        assert [x["date"] for x in q(storage, "SELECT date FROM attendance ORDER BY date")] == ["2026-08-20", "2026-08-21"]

    def test_rows_with_no_employee_number_are_skipped(self, storage, tmp_path):
        rows = [row("1001"), row(None, name="Ghost", date="2026-08-21"), row("1001", date="2026-08-22")]
        out = load(storage, tmp_path, rows)
        assert out["rows_ingested"] == 2
        assert q(storage, "SELECT COUNT(*) AS n FROM employees")[0]["n"] == 1

    def test_a_numeric_employee_number_is_stored_as_text(self, storage, tmp_path):
        load(storage, tmp_path, [row(1001)])
        assert q(storage, "SELECT emp_no FROM attendance")[0]["emp_no"] == "1001"

    def test_leading_zeros_in_a_text_employee_number_survive(self, storage, tmp_path):
        load(storage, tmp_path, [row("00123")])
        assert q(storage, "SELECT emp_no FROM employees")[0]["emp_no"] == "00123"

    def test_a_file_bigger_than_one_insert_page_is_loaded_completely(self, storage, tmp_path):
        start = datetime.date(2026, 1, 1)
        rows = [row(f"E{e:03d}", name=f"Person {e}", date=(start + datetime.timedelta(days=d)).isoformat())
                for e in range(30) for d in range(40)]          # 1200 rows, three pages of 500
        out = load(storage, tmp_path, rows)
        assert out["rows_ingested"] == 1200 and out["employees_seen"] == 30
        assert q(storage, "SELECT COUNT(*) AS n FROM attendance")[0]["n"] == 1200


class TestEmployees:
    def test_the_employee_record_comes_from_the_export(self, storage, tmp_path):
        load(storage, tmp_path, [row("1001", "Ali Khan", dept="Finance", company="IGI General", grade="G7", status="Active")])
        e = q(storage, "SELECT * FROM employees")[0]
        assert (e["emp_no"], e["name"], e["dept"], e["company"], e["grade"], e["status"]) == \
               ("1001", "Ali Khan", "Finance", "IGI General", "G7", "Active")

    def test_an_employee_in_many_rows_is_one_record(self, storage, tmp_path):
        out = load(storage, tmp_path, [row("1001", date=f"2026-08-{d:02d}") for d in range(20, 25)])
        assert out["employees_seen"] == 1
        assert q(storage, "SELECT COUNT(*) AS n FROM employees")[0]["n"] == 1

    def test_a_blank_department_becomes_unassigned(self, storage, tmp_path):
        load(storage, tmp_path, [row(dept=None)])
        assert q(storage, "SELECT dept FROM employees")[0]["dept"] == "Unassigned"

    def test_a_whitespace_only_department_becomes_unassigned(self, storage, tmp_path):
        load(storage, tmp_path, [row(dept="   ")])
        assert q(storage, "SELECT dept FROM employees")[0]["dept"] == "Unassigned"

    def test_a_blank_company_grade_and_status_are_stored_as_null(self, storage, tmp_path):
        load(storage, tmp_path, [row(company="  ", grade=None, status="")])
        e = q(storage, "SELECT * FROM employees")[0]
        assert e["company"] is None and e["grade"] is None and e["status"] is None

    def test_stray_whitespace_in_names_departments_and_companies_is_cleaned(self, storage, tmp_path):
        load(storage, tmp_path, [row(name="  Ali   Khan ", dept="Human  Resources ", company=" IGI  General")])
        e = q(storage, "SELECT * FROM employees")[0]
        assert (e["name"], e["dept"], e["company"]) == ("Ali Khan", "Human Resources", "IGI General")

    def test_two_spellings_of_a_department_across_uploads_stay_one_department(self, storage, tmp_path):
        load(storage, tmp_path, [row("1", dept="Human Resources")], "a.xlsx")
        load(storage, tmp_path, [row("2", dept="Human  Resources ", date="2026-08-21")], "b.xlsx")
        assert [d["dept"] for d in q(storage, "SELECT DISTINCT dept FROM employees")] == ["Human Resources"]

    def test_the_employee_without_a_name_cannot_be_stored(self, storage, tmp_path):
        with pytest.raises(Exception):
            load(storage, tmp_path, [row("1001", name=None)])

    def test_a_failed_upload_leaves_nothing_behind(self, storage, tmp_path):
        rows = [row("1001", date="2026-08-20"), row("1002", name=None, date="2026-08-21")]
        with pytest.raises(Exception):
            load(storage, tmp_path, rows)
        for table in ("attendance", "employees", "upload_batches"):
            assert q(storage, f"SELECT COUNT(*) AS n FROM {table}")[0]["n"] == 0


class TestReupload:
    def test_the_same_day_uploaded_again_is_updated_not_duplicated(self, storage, tmp_path):
        load(storage, tmp_path, [row("1001", date="2026-08-20", time_in="09:00")], "first.xlsx")
        load(storage, tmp_path, [row("1001", date="2026-08-20", time_in="10:00")], "second.xlsx")
        rows = q(storage, "SELECT * FROM attendance")
        assert len(rows) == 1
        assert rows[0]["time_in"] == "10:00:00" and rows[0]["late_min"] == 45 and rows[0]["code"] == "L"

    def test_the_row_now_belongs_to_the_latest_upload(self, storage, tmp_path):
        load(storage, tmp_path, [row("1001", date="2026-08-20")], "first.xlsx")
        load(storage, tmp_path, [row("1001", date="2026-08-20")], "second.xlsx")
        assert q(storage, "SELECT upload_batch_id FROM attendance")[0]["upload_batch_id"] == 2

    def test_new_dates_are_added_beside_the_old_ones(self, storage, tmp_path):
        load(storage, tmp_path, [row("1001", date="2026-08-20")], "first.xlsx")
        load(storage, tmp_path, [row("1001", date="2026-08-21")], "second.xlsx")
        assert [r["date"] for r in q(storage, "SELECT date FROM attendance ORDER BY date")] == ["2026-08-20", "2026-08-21"]

    def test_a_correction_can_turn_a_late_day_into_leave(self, storage, tmp_path):
        load(storage, tmp_path, [row("1001", date="2026-08-20", time_in="10:00")], "first.xlsx")
        load(storage, tmp_path, [row("1001", date="2026-08-20", remarks="Annual Leave", time_in=None, time_out=None)], "fix.xlsx")
        r = q(storage, "SELECT * FROM attendance")[0]
        assert (r["code"], r["late_min"], r["time_in"]) == ("V", 0, None)

    def test_the_employee_record_follows_the_latest_export(self, storage, tmp_path):
        load(storage, tmp_path, [row("1001", dept="Finance", grade="G1", company="IGI General")], "first.xlsx")
        load(storage, tmp_path, [row("1001", dept="IT", grade="G2", company="IGI Life", date="2026-08-21")], "second.xlsx")
        e = q(storage, "SELECT * FROM employees")[0]
        assert (e["dept"], e["grade"], e["company"]) == ("IT", "G2", "IGI Life")
        assert q(storage, "SELECT COUNT(*) AS n FROM employees")[0]["n"] == 1

    def test_other_employees_are_untouched_by_an_upload_that_does_not_mention_them(self, storage, tmp_path):
        load(storage, tmp_path, [row("1001", date="2026-08-20"), row("1002", "Sara", date="2026-08-20")], "first.xlsx")
        load(storage, tmp_path, [row("1001", date="2026-08-21")], "second.xlsx")
        assert q(storage, "SELECT COUNT(*) AS n FROM employees")[0]["n"] == 2
        assert q(storage, "SELECT COUNT(*) AS n FROM attendance WHERE emp_no = '1002'")[0]["n"] == 1

    def test_the_same_file_twice_gives_the_same_data_and_two_log_entries(self, storage, tmp_path):
        rows = [row("1001", date=f"2026-08-{d}") for d in (20, 21, 22)]
        load(storage, tmp_path, rows, "a.xlsx")
        before = q(storage, "SELECT emp_no, date, code, late_min FROM attendance ORDER BY date")
        load(storage, tmp_path, rows, "a.xlsx")
        assert q(storage, "SELECT emp_no, date, code, late_min FROM attendance ORDER BY date") == before
        assert q(storage, "SELECT COUNT(*) AS n FROM upload_batches")[0]["n"] == 2


class TestRejectedFiles:
    def test_a_file_missing_required_columns_is_rejected_before_anything_is_written(self, storage, tmp_path):
        headers = [h for h in fx.HEADERS if h != "Time In"]
        with pytest.raises(ValueError, match="time_in"):
            load(storage, tmp_path, [row()], headers=headers)
        for table in ("attendance", "employees", "upload_batches"):
            assert q(storage, f"SELECT COUNT(*) AS n FROM {table}")[0]["n"] == 0

    def test_a_file_that_is_not_a_spreadsheet_raises(self, storage, tmp_path):
        p = tmp_path / "bad.xlsx"
        p.write_bytes(b"this is not a zip file")
        with pytest.raises(Exception):
            ingest_file(str(p), "bad.xlsx")

    def test_only_the_first_sheet_is_read(self, storage, tmp_path):
        wb = fx.make_workbook([row("1001")])
        second = wb.create_sheet("Other")
        second.append(fx.HEADERS)
        second.append([row("9999").get(h) for h in fx.HEADERS])
        path = tmp_path / "two.xlsx"
        wb.save(path)
        out = ingest_file(str(path), "two.xlsx")
        assert out["employees_seen"] == 1
        assert q(storage, "SELECT emp_no FROM employees")[0]["emp_no"] == "1001"

    def test_formula_cells_are_read_as_their_stored_values(self, storage, tmp_path):
        wb = fx.make_workbook([row("1001")])
        wb.active["A2"] = "=1000+1"        # never calculated, so openpyxl has no cached value for it
        path = tmp_path / "f.xlsx"
        wb.save(path)
        out = ingest_file(str(path), "f.xlsx")
        assert out["rows_ingested"] == 0          # no cached value: the employee number is empty, so the row is skipped
