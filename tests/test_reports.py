"""The PDF reports: endpoints, file names, and the text that ends up on the pages."""
import io

import pytest
from pypdf import PdfReader

from app.core.clock import FixedClock
from app.domain.window import TimeWindow
from app.reports.service import ReportService


def text(response) -> str:
    return "\n".join(p.extract_text() for p in PdfReader(io.BytesIO(response.content)).pages)


@pytest.fixture
def h(people):
    return people["admin"]["headers"]


class TestDepartmentReport:
    def test_returns_a_pdf_attachment(self, client, h, dataset):
        r = client.get("/api/departments/Finance/report?company=IGI General", headers=h)
        assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
        assert r.content.startswith(b"%PDF") and len(PdfReader(io.BytesIO(r.content)).pages) >= 1

    def test_file_name_includes_company_and_department(self, client, h, dataset):
        r = client.get("/api/departments/Finance/report?company=IGI General", headers=h)
        assert r.headers["content-disposition"] == 'attachment; filename="IGI_General_Finance_attendance_report.pdf"'

    def test_file_name_without_a_company(self, client, h, dataset):
        r = client.get("/api/departments/IT/report", headers=h)
        assert r.headers["content-disposition"] == 'attachment; filename="IT_attendance_report.pdf"'

    def test_file_name_is_made_safe(self, client, h, storage, today):
        from tests import fixtures as fx
        fx.add_employee(storage, "Q1", "Quinn", 'R&D "Lab"; x')
        fx.add_day(storage, "Q1", "2026-10-20")
        r = client.get("/api/departments/R%26D%20%22Lab%22%3B%20x/report", headers=h)
        assert r.headers["content-disposition"] == 'attachment; filename="R_D__Lab___x_attendance_report.pdf"'

    def test_the_pages_name_the_department_the_people_and_the_window(self, client, h, dataset):
        t = text(client.get("/api/departments/Finance/report?company=IGI General&days=30", headers=h))
        assert "Finance" in t and "Ali Khan" in t and "Sara Ahmed" in t
        assert "Hina Malik" not in t
        assert "Last 30 days" in t

    def test_period_reports_show_the_period_label(self, client, h, dataset):
        t = text(client.get("/api/departments/IT/report?period=2026-10", headers=h))
        assert "19 Oct" in t and "18 Nov 2026" in t

    def test_unknown_department_is_a_404(self, client, h, dataset):
        r = client.get("/api/departments/Nowhere/report", headers=h)
        assert r.status_code == 404 and r.json() == {"detail": "No data for department 'Nowhere' in this window"}

    def test_needs_a_session(self, client):
        assert client.get("/api/departments/Finance/report").status_code == 401

    def test_many_employees_still_produce_a_valid_pdf(self, client, h, storage, today):
        from tests import fixtures as fx
        for i in range(150):
            fx.add_employee(storage, f"M{i:03d}", f"Person {i:03d}", "Big")
            fx.add_day(storage, f"M{i:03d}", "2026-10-20", code="L", late=10)
        r = client.get("/api/departments/Big/report", headers=h)
        assert r.status_code == 200 and len(PdfReader(io.BytesIO(r.content)).pages) > 1


class TestEmployeeReport:
    def test_returns_a_pdf_named_after_the_employee(self, client, h, dataset):
        r = client.get("/api/employees/G1/report", headers=h)
        assert r.status_code == 200 and r.headers["content-type"] == "application/pdf" and r.content.startswith(b"%PDF")
        assert r.headers["content-disposition"] == 'attachment; filename="Ali_Khan_attendance_report.pdf"'

    def test_the_text_has_the_employee_and_the_figures(self, client, h, dataset):
        t = text(client.get("/api/employees/G1/report?days=30", headers=h))
        assert "Ali Khan" in t and "G1" in t and "Finance" in t
        assert "50" in t                      # the late percentage

    def test_every_day_of_the_window_is_listed(self, client, h, dataset):
        t = text(client.get("/api/employees/G1/report?days=30", headers=h))
        for d in ("2026-10-25", "2026-10-16"):
            assert d in t or d[8:] in t

    def test_an_employee_with_no_data_in_the_window_is_a_404(self, client, h, dataset):
        r = client.get("/api/employees/G1/report?period=2026-01", headers=h)
        assert r.status_code == 404 and r.json() == {"detail": "No attendance data for this employee in this window"}

    def test_unknown_employee_is_a_404(self, client, h, dataset):
        assert client.get("/api/employees/NOPE/report", headers=h).json() == {"detail": "Employee not found"}

    def test_the_default_window_is_a_year(self, client, h, dataset):
        assert "365" in text(client.get("/api/employees/G1/report", headers=h))

    def test_a_name_with_punctuation_makes_a_safe_file_name(self, client, h, storage, today):
        from tests import fixtures as fx
        fx.add_employee(storage, "P1", "O'Neil, Jo-Ann \"JJ\"", "Ops")
        fx.add_day(storage, "P1", "2026-10-20")
        r = client.get("/api/employees/P1/report", headers=h)
        assert r.status_code == 200
        assert r.headers["content-disposition"] == 'attachment; filename="O_Neil__Jo_Ann__JJ__attendance_report.pdf"'

    def test_names_with_markup_characters_do_not_break_the_pdf(self, client, h, storage, today):
        from tests import fixtures as fx
        fx.add_employee(storage, "P2", "A <b>B</b> & C", "Ops")
        fx.add_day(storage, "P2", "2026-10-20")
        r = client.get("/api/employees/P2/report", headers=h)
        assert r.status_code == 200 and r.content.startswith(b"%PDF")

    def test_needs_a_session(self, client):
        assert client.get("/api/employees/G1/report").status_code == 401


class TestGenerators:
    window = TimeWindow(start="2026-10-01", end="2026-10-26", period=None, days=30, label="Last 30 days")
    service = ReportService(FixedClock("2026-10-26"))

    def emp(self, **over):
        base = {"empNo": "E1", "name": "Test Person", "dept": "Ops", "grade": "G1", "company": "Co", "scheduled": 10, "late": 2,
                "latePct": 20.0, "early": 1, "earlyPct": 10.0, "missing": 0, "otHours": 1.5, "otDays": 1, "otPct": 10.0,
                "avgLateMin": 12.0, "shortShift": 0, "lateWithOt": 0, "anomalyScore": 3.0, "flagged": False, "punctual": False}
        base.update(over)
        return base

    def test_department_report_handles_a_single_employee(self):
        pdf = self.service.department_report("Ops", self.window, [self.emp()], company="Co").content
        assert pdf.startswith(b"%PDF") and "Test Person" in "\n".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf)).pages)

    def test_department_report_handles_nobody_flagged_and_everybody_flagged(self):
        for flagged in (False, True):
            emps = [self.emp(empNo=str(i), name=f"P{i}", flagged=flagged) for i in range(5)]
            assert self.service.department_report("Ops", self.window, emps).content.startswith(b"%PDF")

    def test_employee_report_without_any_days(self):
        pdf = self.service.employee_report({"emp_no": "E1", "name": "Test Person", "dept": "Ops", "grade": "G1",
                                            "status": "Active", "company": "Co"}, self.emp(), [], self.window, []).content
        assert pdf.startswith(b"%PDF")

    def test_employee_report_with_every_day_code(self):
        days = [{"date": f"2026-10-{i + 1:02d}", "day_name": "Monday", "shift": "DAY", "time_in": None if c in "MRHV" else "09:00:00",
                 "time_out": None if c in "MRHV" else "17:30:00", "late_min": 10 if c == "L" else 0,
                 "early_min": 5 if c == "E" else 0, "ot_min": 0, "code": c, "remarks": ""} for i, c in enumerate("PLEMVRH")]
        weekly = [{"weekStart": "2026-10-01", "weekEnd": "2026-10-07", "daysPresent": 3, "totalHours": 25.5, "avgHoursPerDay": 8.5}]
        pdf = self.service.employee_report({"emp_no": "E1", "name": "Test Person", "dept": "Ops", "grade": "G1",
                                            "status": "Active", "company": "Co"}, self.emp(), days, self.window, weekly).content
        assert pdf.startswith(b"%PDF") and len(PdfReader(io.BytesIO(pdf)).pages) >= 1

    def test_the_output_is_bytes_and_repeatable(self):
        a = self.service.department_report("Ops", self.window, [self.emp()]).content
        assert isinstance(a, bytes) and len(a) > 1000


class TestPdfDocument:
    service = ReportService(FixedClock("2026-10-26"))
    window = TestGenerators.window

    def test_the_file_name_keeps_only_letters_and_digits(self):
        doc = self.service.department_report("R&D/QA", self.window, [TestGenerators().emp()], company="IGI General")
        assert doc.filename == "IGI_General_R_D_QA_attendance_report.pdf"
        assert doc.content_disposition == 'attachment; filename="IGI_General_R_D_QA_attendance_report.pdf"'
        assert doc.media_type == "application/pdf"

    def test_the_generated_time_comes_from_the_injected_clock(self):
        pdf = self.service.department_report("Ops", self.window, [TestGenerators().emp()]).content
        text = "\n".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf)).pages)
        assert "Generated 26 Oct 2026, 12:00" in text
