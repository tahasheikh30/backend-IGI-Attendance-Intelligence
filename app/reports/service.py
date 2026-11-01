import re
from collections.abc import Sequence
from dataclasses import dataclass

from app.core.clock import Clock
from app.domain.stats import EmployeeStats
from app.domain.window import TimeWindow
from app.reports.department import DepartmentReport
from app.reports.employee import EmployeeReport


@dataclass(frozen=True)
class PdfDocument:
    content: bytes
    filename: str

    @property
    def media_type(self) -> str:
        return "application/pdf"

    @property
    def content_disposition(self) -> str:
        return f'attachment; filename="{self.filename}"'


def _safe_filename_part(text: str) -> str:
    """Anything but letters and digits becomes '_' (also what keeps a header-injecting name harmless)."""
    return re.sub(r"[^A-Za-z0-9]", "_", text)


class ReportService:
    """Builds the downloadable PDF reports."""

    def __init__(self, clock: Clock) -> None:
        self._clock = clock

    def department_report(
        self, dept: str, window: TimeWindow, employees: Sequence[EmployeeStats], company: str | None = None
    ) -> PdfDocument:
        report = DepartmentReport(dept, window, employees, self._clock.now(), company)
        label = f"{company}_{dept}" if company else dept
        return PdfDocument(report.render(), f"{_safe_filename_part(label)}_attendance_report.pdf")

    def employee_report(
        self,
        employee: dict,
        stats: EmployeeStats,
        daily_rows: Sequence[dict],
        window: TimeWindow,
        weekly_hours: Sequence[dict] | None = None,
    ) -> PdfDocument:
        report = EmployeeReport(employee, stats, daily_rows, window, self._clock.now(), weekly_hours)
        return PdfDocument(report.render(), f"{_safe_filename_part(employee['name'])}_attendance_report.pdf")
