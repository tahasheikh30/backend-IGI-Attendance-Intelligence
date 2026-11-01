import datetime
from collections import Counter
from collections.abc import Sequence

from reportlab.platypus import Flowable, KeepTogether, Paragraph, Spacer

from app.domain.attendance import AttendanceCode
from app.domain.stats import EmployeeStats
from app.domain.window import TimeWindow
from app.reports import theme
from app.reports.base import PdfReport
from app.reports.components import escape, kpi_table, line_chart, log_legend, row_highlight, styled_table

CODE_LABELS = {
    AttendanceCode.ON_TIME.value: "On time",
    AttendanceCode.LATE.value: "Late",
    AttendanceCode.LEFT_EARLY.value: "Early leave",
    AttendanceCode.MISSING_PUNCH.value: "Missing punch",
    AttendanceCode.ON_LEAVE.value: "Leave",
    AttendanceCode.REST_DAY.value: "Rest day",
    AttendanceCode.HOLIDAY.value: "Holiday",
}

_NOT_WORKED = (AttendanceCode.REST_DAY.value, AttendanceCode.HOLIDAY.value)
MAX_TREND_POINTS = 26  # the late-minutes chart is sampled down to roughly this many days


class EmployeeReport(PdfReport):
    def __init__(
        self,
        employee: dict,
        stats: EmployeeStats,
        daily_rows: Sequence[dict],
        window: TimeWindow,
        generated_at: datetime.datetime,
        weekly_hours: Sequence[dict] | None = None,
    ) -> None:
        super().__init__(generated_at)
        self._employee = employee
        self._stats = stats
        self._days = list(daily_rows)
        self._window = window
        self._weekly_hours = list(weekly_hours or [])

    def title(self) -> str:
        return f"Attendance Report - {escape(self._employee['name'])}"

    def subtitle(self) -> str:
        e = self._employee
        grade = e.get("grade") or "—"  # computed here: a backslash inside an f-string needs Python 3.12
        return (
            f"{escape(e['dept'])} · {escape(grade)} · ID {escape(str(e['emp_no']))} · "
            f"{escape(self._window.label)} · Generated {self.generated}"
        )

    def content(self) -> list[Flowable]:
        flow: list[Flowable] = [kpi_table(self._kpis())]
        if self._weekly_hours:
            flow += self._weekly_hours_section()
        flow.append(self._composition_section())
        trend = self._late_trend_section()
        if trend:
            flow.append(trend)
        flow += self._daily_log_section()
        return flow

    # -- sections ---------------------------------------------------------------------------

    def _kpis(self) -> list[tuple[str, object]]:
        s = self._stats
        if s.get("punctual"):
            status = "Punctual"
        elif s.get("flagged"):
            status = "Flagged - not punctual"
        else:
            status = "Within normal range"
        return [
            (
                "Late (% of scheduled days)",
                f"{s['latePct']}% ({s['late']} of {s['scheduled']} days, avg {s['avgLateMin']}m late)",
            ),
            ("Early leave (% of scheduled days)", f"{s['earlyPct']}% ({s['early']} days)"),
            ("Late hours (hours)", f"{s['otHours']}h across {s['otDays']} days"),
            ("Missing punches (days)", s["missing"]),
            ("Short shifts (days, late + left early)", s.get("shortShift", 0)),
            ("Late but stayed for late hours (days)", s.get("lateWithOt", 0)),
            ("Status", status),
        ]

    def _weekly_hours_section(self) -> list[Flowable]:
        body = [
            [w["weekStart"], str(w["daysPresent"]), f"{w['totalHours']}h", f"{w['avgHoursPerDay']}h"]
            for w in self._weekly_hours
        ]
        return [
            Paragraph("Time spent in office, by week", theme.HEADING),
            Paragraph(
                "Total hours between clock-in and clock-out on days actually worked "
                "(rest days, holidays, leave, and missing punches excluded). All figures in hours.",
                theme.NOTE,
            ),
            Spacer(1, 6),
            styled_table(
                ["Week starting", "Days present", "Total hours", "Avg hours / day"],
                body,
                [110, 90, 90, 100],
                font_size=8.5,
            ),
        ]

    def _composition_section(self) -> Flowable:
        counts = Counter(d["code"] for d in self._days)
        body = [[CODE_LABELS.get(code, code), str(n)] for code, n in sorted(counts.items(), key=lambda x: -x[1])]
        table = styled_table(["Type", "Days"], body, [120, 60], font_size=8.5, zebra=False, repeat_header=False)
        return KeepTogether([Paragraph("Attendance composition", theme.HEADING), table])

    def _late_trend_section(self) -> Flowable | None:
        worked = [d for d in self._days if d["code"] not in _NOT_WORKED]
        sampled = worked[:: max(1, len(worked) // MAX_TREND_POINTS)]
        if not sampled:
            return None
        # KeepTogether so a heading near the bottom of a page is never orphaned from its chart.
        return KeepTogether(
            [
                Paragraph("Late minutes over time", theme.HEADING),
                line_chart(
                    [d["date"][5:] for d in sampled],
                    [("Late (min)", [d["late_min"] or 0 for d in sampled], theme.DANGER)],
                ),
            ]
        )

    def _daily_log_section(self) -> list[Flowable]:
        flow: list[Flowable] = [
            Paragraph(f"Daily attendance log ({len(self._days)} days)", theme.HEADING),
            Paragraph(
                "Every day in the period, with problem days highlighted: late arrival "
                "in red, left early in yellow (even on days the employee otherwise "
                "arrived on time), short shift (late AND left early the same day) in "
                "orange, and missing punch in purple.",
                theme.NOTE,
            ),
            Spacer(1, 4),
            log_legend(),
            Spacer(1, 6),
        ]
        if not self._days:
            flow.append(Paragraph("No attendance data in this period.", theme.BODY))
            return flow

        body = [
            [
                d["date"],
                (d.get("day_name") or "")[:3],
                CODE_LABELS.get(d["code"], d["code"]),
                d.get("time_in") or "—",
                d.get("time_out") or "—",
                str(d["late_min"] or 0),
                str(d.get("early_min") or 0),
            ]
            for d in self._days
        ]
        highlights = {i: bg for i, d in enumerate(self._days, start=1) if (bg := row_highlight(d))}
        flow.append(
            styled_table(
                ["Date", "Day", "Type", "Time in", "Time out", "Late (min)", "Early (min)"],
                body,
                [58, 28, 62, 52, 52, 52, 52],
                padding=3,
                row_backgrounds=highlights,
            )
        )
        return flow
