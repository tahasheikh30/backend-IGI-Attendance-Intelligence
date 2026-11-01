import datetime
from collections.abc import Sequence

from reportlab.platypus import Flowable, KeepTogether, Paragraph, Spacer

from app.domain.stats import Cohort, EmployeeStats
from app.domain.window import TimeWindow
from app.reports import theme
from app.reports.base import PdfReport
from app.reports.components import bar_chart, escape, kpi_table, styled_table

TOP_LATE_COUNT = 12


def _short_name(full_name: str) -> str:
    """'Ali Raza Khan' -> 'Ali K.' (fits under a bar)."""
    parts = full_name.split()
    return f"{parts[0]} {parts[-1][:1] + '.' if len(parts) > 1 else ''}"


class DepartmentReport(PdfReport):
    def __init__(
        self,
        dept: str,
        window: TimeWindow,
        employees: Sequence[EmployeeStats],
        generated_at: datetime.datetime,
        company: str | None = None,
    ) -> None:
        super().__init__(generated_at)
        self._dept = dept
        self._company = company
        self._window = window
        self._employees = list(employees)

    def title(self) -> str:
        # The company prefix tells apart a department name shared by several companies.
        if self._company:
            return f"Attendance Report - {escape(self._company)} · {escape(self._dept)}"
        return f"Attendance Report - {escape(self._dept)}"

    def subtitle(self) -> str:
        return f"{escape(self._window.label)} · Generated {self.generated}"

    def content(self) -> list[Flowable]:
        count = len(self._employees)
        top = sorted(self._employees, key=lambda e: -e["latePct"])[:TOP_LATE_COUNT]
        return [
            kpi_table(self._kpis()),
            KeepTogether(
                [
                    Paragraph(f"Late rate - highest {TOP_LATE_COUNT} employees", theme.HEADING),
                    bar_chart([_short_name(e["name"]) for e in top], [e["latePct"] for e in top]),
                ]
            ),
            Paragraph(f"All employees ({count})", theme.HEADING),
            Paragraph(
                "Sorted by anomaly score - deviation from department norms plus missing punches.", theme.NOTE
            ),
            Spacer(1, 6),
            self._employee_table(),
        ]

    def _kpis(self) -> list[tuple[str, object]]:
        cohort = Cohort(self._employees)
        return [
            ("Employees (headcount)", len(cohort) or 1),
            ("Average late rate (% of scheduled days)", f"{cohort.mean('latePct')}%"),
            ("Average early-leave rate (% of scheduled days)", f"{cohort.mean('earlyPct')}%"),
            ("Average late hours (hours)", f"{cohort.mean('otHours')}h"),
            ("Missing punches (days, total)", cohort.total("missing")),
            ("Short shifts (days, late + left early)", sum(e.get("shortShift", 0) for e in self._employees)),
            ("Flagged as not punctual (employees)", cohort.count(lambda e: bool(e.get("flagged")))),
            ("Punctual employees (headcount)", cohort.count(lambda e: bool(e.get("punctual")))),
        ]

    def _employee_table(self):
        header = ["Name", "Dept", "Late % (days)", "Early % (days)", "Late hrs", "Missing (days)", "Status"]
        body, extra = [], []
        for i, e in enumerate(self._employees, start=1):
            status = "Punctual" if e.get("punctual") else ("Flagged" if e.get("flagged") else "")
            body.append(
                [e["name"], e["dept"], f"{e['latePct']}%", f"{e['earlyPct']}%", f"{e['otHours']}h", str(e["missing"]), status]
            )
            if e.get("flagged"):
                extra.append(("TEXTCOLOR", (2, i), (2, i), theme.DANGER))
                extra.append(("TEXTCOLOR", (6, i), (6, i), theme.DANGER))
            elif e.get("punctual"):
                extra.append(("TEXTCOLOR", (6, i), (6, i), theme.SUCCESS))
        return styled_table(header, body, [92, 78, 58, 58, 48, 58, 50], extra_style=extra)
