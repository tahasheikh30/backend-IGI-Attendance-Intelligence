"""
Builds downloadable PDF reports with ReportLab (pure Python, no system
dependencies like wkhtmltopdf/Cairo needed - just `pip install reportlab`).

The IGI logo lives in this backend's own assets/ folder (not reached
across to the frontend repo) since backend and frontend are deployed as
separate services/repos - see LOGO_PATH below. It's drawn directly on
every page's canvas (not as a flowable), so it repeats identically on
page 2, 3, etc. of multi-page reports, not just the first page.

Two entry points:
  generate_department_report(dept, window, emps)          -> bytes
  generate_employee_report(emp, stats, daily_rows, window) -> bytes

`window` is the {start, end, period, days, label} dict from
analytics_core.resolve_window -- covers both the rolling day-count window
and the company's 19th-18th period, so a report always describes whichever
one actually produced its numbers.
"""

import datetime
import io
import os
# ReportLab's Paragraph flowable parses its text as a small XML/HTML-like
# markup language (<b>, <font>, <a href>, <img src>, ...). Any value that
# reaches Paragraph() has to be escaped first if it didn't originate as a
# fixed string literal in this file -- otherwise a name/department/company
# value coming from an uploaded attendance export (or a query param on the
# report routes) could inject markup, break rendering, or -- via <img
# src="http://...">  -- make this server fetch an attacker-controlled URL
# while building the PDF. Table cells built from plain strings elsewhere in
# this module are NOT affected (Table draws plain-string cells as literal
# text, it does not run them through the Paragraph markup parser) -- only
# values passed into Paragraph(...) need this.
from xml.sax.saxutils import escape as _esc

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, KeepTogether,
)
from reportlab.graphics.shapes import Drawing
from reportlab.graphics.charts.barcharts import VerticalBarChart
from reportlab.graphics.charts.linecharts import HorizontalLineChart

ACCENT = colors.HexColor("#1C74B8")
ACCENT_DARK = colors.HexColor("#12507F")
DANGER = colors.HexColor("#C0432A")
WARN = colors.HexColor("#A5680B")
SUCCESS = colors.HexColor("#0F6E56")
MUTED = colors.HexColor("#6E7480")
BORDER = colors.HexColor("#DCE3EC")
ROW_ALT = colors.HexColor("#F5F7FA")

# Row-highlight colors for the daily attendance log. A day can be late,
# early, both (short shift), or neither -- checked in that priority order
# by _row_highlight() below.
LATE_BG = colors.HexColor("#FBD7D3")          # red - late arrival
EARLY_BG = colors.HexColor("#FFF1B8")         # yellow - left early
SHORT_SHIFT_BG = colors.HexColor("#FBE2BE")   # orange - late AND left early
MISSING_BG = colors.HexColor("#E5DFF0")       # light purple - missing punch

LOGO_PATH = os.path.join(os.path.dirname(__file__), "assets", "igi-logo.png")
LOGO_SIZE = 26 * mm  # square logo, drawn centered near the top of every page

styles = getSampleStyleSheet()
STYLE_TITLE = ParagraphStyle("ReportTitle", parent=styles["Title"], fontSize=18, textColor=ACCENT_DARK, spaceAfter=2)
STYLE_SUB = ParagraphStyle("ReportSub", parent=styles["Normal"], fontSize=10, textColor=MUTED, spaceAfter=14, alignment=1)
STYLE_H2 = ParagraphStyle("H2", parent=styles["Heading2"], fontSize=12.5, textColor=ACCENT_DARK, spaceBefore=16, spaceAfter=6)
STYLE_BODY = ParagraphStyle("Body", parent=styles["Normal"], fontSize=9.5, textColor=colors.HexColor("#22221F"), leading=13)
STYLE_NOTE = ParagraphStyle("Note", parent=styles["Normal"], fontSize=8, textColor=MUTED, leading=11)
# Table header cells: plain strings never wrap inside a Table, so a header
# label longer than its column (e.g. "Late % (days)") just overflows into
# the next column instead of breaking onto a second line. Wrapping these
# in a Paragraph makes long headers wrap cleanly within their own column.
STYLE_TABLE_HEADER = ParagraphStyle("TableHeader", parent=styles["Normal"], fontSize=8, leading=9.5,
                                     textColor=colors.white, fontName="Helvetica-Bold")


def _header_row(labels):
    return [Paragraph(l, STYLE_TABLE_HEADER) for l in labels]


def _row_highlight(d):
    """Background color for one day in the attendance log, or None for a
    normal day. Checked by early_min/late_min directly rather than the
    day's primary `code` -- a day that's both late and early only ever
    gets code='L' (late takes precedence in ingest.py), which would
    otherwise hide the early departure from highlighting here. Priority:
    short shift (late AND early) > late only > early only > missing punch.
    """
    late = (d.get("late_min") or 0) > 0
    early = (d.get("early_min") or 0) > 0
    if late and early:
        return SHORT_SHIFT_BG
    if late:
        return LATE_BG
    if early:
        return EARLY_BG
    if d.get("code") == "M":
        return MISSING_BG
    return None


def _log_legend():
    data = [["", "Late", "", "Early leave", "", "Short shift", "", "Missing punch"]]
    t = Table(data, colWidths=[10, 42, 10, 68, 10, 68, 10, 82])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (0, 0), LATE_BG),
        ("BACKGROUND", (2, 0), (2, 0), EARLY_BG),
        ("BACKGROUND", (4, 0), (4, 0), SHORT_SHIFT_BG),
        ("BACKGROUND", (6, 0), (6, 0), MISSING_BG),
        ("GRID", (0, 0), (0, 0), 0.5, BORDER),
        ("GRID", (2, 0), (2, 0), 0.5, BORDER),
        ("GRID", (4, 0), (4, 0), 0.5, BORDER),
        ("GRID", (6, 0), (6, 0), 0.5, BORDER),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("TEXTCOLOR", (0, 0), (-1, -1), MUTED),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))
    return t


def _header_flow(title, subtitle):
    # The logo itself is drawn on the page canvas (see _page_decorations),
    # not as a flowable here, so it repeats identically on every page
    # instead of only appearing once at the very start of page 1.
    flow = [Paragraph(title, STYLE_TITLE), Paragraph(subtitle, STYLE_SUB)]
    return flow


def _kpi_table(pairs):
    """pairs: list of (label, value) tuples rendered as a clean 2-col grid,
    label first then the bold value."""
    # Callers currently only ever pass static labels and numeric/computed
    # values here, but escape defensively anyway so a future caller can't
    # silently reintroduce a Paragraph markup injection by passing through
    # an uploaded/user-controlled string.
    rows = [[Paragraph(l, STYLE_NOTE), Paragraph(f"<b>{_esc(str(v))}</b>", STYLE_BODY)] for l, v in pairs]
    t = Table(rows, colWidths=[None, None])
    t.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    return t


def _employee_table(emps, limit=None):
    header = ["Name", "Dept", "Late % (days)", "Early % (days)", "Late hrs", "Missing (days)", "Status"]
    rows = [_header_row(header)]
    shown = emps[:limit] if limit else emps
    for e in shown:
        status = "Punctual" if e.get("punctual") else ("Flagged" if e.get("flagged") else "")
        rows.append([
            e["name"], e["dept"], f'{e["latePct"]}%', f'{e["earlyPct"]}%',
            f'{e["otHours"]}h', str(e["missing"]), status,
        ])
    t = Table(rows, repeatRows=1, colWidths=[92, 78, 58, 58, 48, 58, 50])
    style = [
        ("BACKGROUND", (0, 0), (-1, 0), ACCENT),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTSIZE", (0, 1), (-1, -1), 8),
        ("VALIGN", (0, 0), (-1, 0), "MIDDLE"),
        ("GRID", (0, 0), (-1, -1), 0.5, BORDER),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]
    for i, e in enumerate(shown, start=1):
        if i % 2 == 0:
            style.append(("BACKGROUND", (0, i), (-1, i), ROW_ALT))
        if e.get("flagged"):
            style.append(("TEXTCOLOR", (2, i), (2, i), DANGER))
            style.append(("TEXTCOLOR", (6, i), (6, i), DANGER))
        elif e.get("punctual"):
            style.append(("TEXTCOLOR", (6, i), (6, i), SUCCESS))
    t.setStyle(TableStyle(style))
    return t


def _bar_chart(labels, values, width=460, height=160, max_val=100, color=ACCENT):
    d = Drawing(width, height)
    chart = VerticalBarChart()
    chart.x, chart.y = 35, 20
    chart.width, chart.height = width - 55, height - 40
    chart.data = [values]
    chart.categoryAxis.categoryNames = labels
    chart.categoryAxis.labels.fontSize = 6.5
    chart.categoryAxis.labels.angle = 30
    chart.categoryAxis.labels.dy = -8
    chart.valueAxis.valueMin = 0
    chart.valueAxis.valueMax = max_val
    chart.valueAxis.labels.fontSize = 7
    chart.bars[0].fillColor = color
    chart.barWidth = 6
    d.add(chart)
    return d


def _line_chart(labels, series, width=460, height=150):
    """series: list of (name, values, color)"""
    d = Drawing(width, height)
    chart = HorizontalLineChart()
    chart.x, chart.y = 35, 25
    chart.width, chart.height = width - 55, height - 50
    chart.data = [s[1] for s in series]
    chart.categoryAxis.categoryNames = labels
    chart.categoryAxis.labels.fontSize = 6
    chart.categoryAxis.labels.angle = 30
    chart.categoryAxis.labels.dy = -8
    chart.valueAxis.labels.fontSize = 7
    max_v = max((max(s[1]) for s in series if s[1]), default=1)
    chart.valueAxis.valueMin = 0
    chart.valueAxis.valueMax = max(max_v * 1.2, 1)
    for i, (name, values, color) in enumerate(series):
        chart.lines[i].strokeColor = color
        chart.lines[i].strokeWidth = 1.6
    d.add(chart)
    return d


def _footer(canvas, doc):
    canvas.saveState()
    canvas.setFont("Helvetica", 7.5)
    canvas.setFillColor(MUTED)
    canvas.drawString(20 * mm, 12 * mm, "IGI Holdings - Attendance Intelligence · Part of Packages Group")
    canvas.drawRightString(190 * mm, 12 * mm, f"Page {doc.page}")
    canvas.restoreState()


def _draw_logo(canvas):
    if not os.path.exists(LOGO_PATH):
        return
    try:
        x = (A4[0] - LOGO_SIZE) / 2
        y = A4[1] - LOGO_SIZE - 10 * mm
        canvas.drawImage(LOGO_PATH, x, y, width=LOGO_SIZE, height=LOGO_SIZE,
                          preserveAspectRatio=True, mask="auto")
    except Exception:
        # A missing or unreadable logo file should never break report
        # generation -- the report is still useful without it.
        pass


def _page_decorations(canvas, doc):
    """Drawn on every page: logo at the top, footer at the bottom."""
    canvas.saveState()
    _draw_logo(canvas)
    canvas.restoreState()
    _footer(canvas, doc)


def generate_department_report(dept: str, window: dict, emps: list[dict], company: str | None = None) -> bytes:
    """window: the {start, end, period, days, label} dict from
    analytics_core.resolve_window -- `label` already reads either
    "Last N days" or the period's own "19 Aug - 18 Sep 2026" range, so the
    report always describes whichever window mode produced these numbers."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, topMargin=39 * mm, bottomMargin=18 * mm,
                             leftMargin=20 * mm, rightMargin=20 * mm)
    generated = datetime.datetime.now().strftime("%d %b %Y, %H:%M")
    # Company prefix disambiguates a department name that isn't guaranteed
    # unique across companies (e.g. two companies both having "Finance").
    # dept/company are escaped before going into the Paragraph title below --
    # see the module-level comment on _esc for why.
    dept_safe = _esc(dept)
    title = f"Attendance Report - {_esc(company)} · {dept_safe}" if company else f"Attendance Report - {dept_safe}"
    flow = _header_flow(
        title,
        f"{_esc(window['label'])} · Generated {generated}",
    )

    n = len(emps) or 1
    kpis = [
        ("Employees (headcount)", n),
        ("Average late rate (% of scheduled days)", f'{round(sum(e["latePct"] for e in emps) / n, 1)}%'),
        ("Average early-leave rate (% of scheduled days)", f'{round(sum(e["earlyPct"] for e in emps) / n, 1)}%'),
        ("Average late hours (hours)", f'{round(sum(e["otHours"] for e in emps) / n, 1)}h'),
        ("Missing punches (days, total)", sum(e["missing"] for e in emps)),
        ("Short shifts (days, late + left early)", sum(e.get("shortShift", 0) for e in emps)),
        ("Flagged as not punctual (employees)", sum(1 for e in emps if e.get("flagged"))),
        ("Punctual employees (headcount)", sum(1 for e in emps if e.get("punctual"))),
    ]
    flow.append(_kpi_table(kpis))

    top = sorted(emps, key=lambda e: -e["latePct"])[:12]
    flow.append(KeepTogether([
        Paragraph("Late rate - highest 12 employees", STYLE_H2),
        _bar_chart(
            [e["name"].split()[0] + " " + (e["name"].split()[-1][:1] + "." if len(e["name"].split()) > 1 else "") for e in top],
            [e["latePct"] for e in top],
        ),
    ]))

    flow.append(Paragraph(f"All employees ({n})", STYLE_H2))
    flow.append(Paragraph("Sorted by anomaly score - deviation from department norms plus missing punches.", STYLE_NOTE))
    flow.append(Spacer(1, 6))
    flow.append(_employee_table(emps))

    doc.build(flow, onFirstPage=_page_decorations, onLaterPages=_page_decorations)
    return buf.getvalue()


CODE_LABELS = {
    "P": "On time", "L": "Late", "E": "Early leave", "M": "Missing punch",
    "V": "Leave", "R": "Rest day", "H": "Holiday",
}


def generate_employee_report(emp: dict, stats: dict, daily_rows: list[dict], window: dict,
                              weekly_hours: list[dict] | None = None) -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, topMargin=39 * mm, bottomMargin=18 * mm,
                             leftMargin=20 * mm, rightMargin=20 * mm)
    generated = datetime.datetime.now().strftime("%d %b %Y, %H:%M")
    # name/dept/grade/emp_no all originate from the uploaded attendance
    # export, not from a hardcoded string in this file -- escape before they
    # reach Paragraph() (see module-level comment on _esc).
    flow = _header_flow(
        f"Attendance Report - {_esc(emp['name'])}",
        f"{_esc(emp['dept'])} · {_esc(emp.get('grade') or '—')} · ID {_esc(str(emp['emp_no']))} · "
        f"{_esc(window['label'])} · Generated {generated}",
    )

    kpis = [
        ("Late (% of scheduled days)", f'{stats["latePct"]}% ({stats["late"]} of {stats["scheduled"]} days, avg {stats["avgLateMin"]}m late)'),
        ("Early leave (% of scheduled days)", f'{stats["earlyPct"]}% ({stats["early"]} days)'),
        ("Late hours (hours)", f'{stats["otHours"]}h across {stats["otDays"]} days'),
        ("Missing punches (days)", stats["missing"]),
        ("Short shifts (days, late + left early)", stats.get("shortShift", 0)),
        ("Late but stayed for late hours (days)", stats.get("lateWithOt", 0)),
        ("Status", "Punctual" if stats.get("punctual") else
                   ("Flagged - not punctual" if stats.get("flagged") else "Within normal range")),
    ]
    flow.append(_kpi_table(kpis))

    if weekly_hours:
        flow.append(Paragraph("Time spent in office, by week", STYLE_H2))
        flow.append(Paragraph(
            "Total hours between clock-in and clock-out on days actually worked "
            "(rest days, holidays, leave, and missing punches excluded). All figures in hours.",
            STYLE_NOTE,
        ))
        flow.append(Spacer(1, 6))
        wk_header = ["Week starting", "Days present", "Total hours", "Avg hours / day"]
        wk_rows = [_header_row(wk_header)] + [
            [w["weekStart"], str(w["daysPresent"]), f'{w["totalHours"]}h', f'{w["avgHoursPerDay"]}h']
            for w in weekly_hours
        ]
        wk_table = Table(wk_rows, repeatRows=1, colWidths=[110, 90, 90, 100])
        wk_style = [
            ("BACKGROUND", (0, 0), (-1, 0), ACCENT),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTSIZE", (0, 0), (-1, -1), 8.5),
            ("GRID", (0, 0), (-1, -1), 0.5, BORDER),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]
        for i in range(1, len(wk_rows)):
            if i % 2 == 0:
                wk_style.append(("BACKGROUND", (0, i), (-1, i), ROW_ALT))
        wk_table.setStyle(TableStyle(wk_style))
        flow.append(wk_table)

    counts = {}
    for d in daily_rows:
        counts[d["code"]] = counts.get(d["code"], 0) + 1
    mix_rows = [_header_row(["Type", "Days"])] + [[CODE_LABELS.get(c, c), str(n)] for c, n in sorted(counts.items(), key=lambda x: -x[1])]
    mix_table = Table(mix_rows, colWidths=[120, 60])
    mix_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), ACCENT),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTSIZE", (0, 0), (-1, -1), 8.5),
        ("GRID", (0, 0), (-1, -1), 0.5, BORDER),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    flow.append(KeepTogether([Paragraph("Attendance composition", STYLE_H2), mix_table]))

    trend_rows = [d for d in daily_rows if d["code"] not in ("R", "H")]
    step = max(1, len(trend_rows) // 26)
    sampled = trend_rows[::step]
    if sampled:
        # KeepTogether so ReportLab never splits the heading onto one page
        # and the chart onto the next -- without it, a heading that lands
        # near the bottom of a page gets orphaned there while the chart
        # (a single large flowable) moves to the next page on its own.
        flow.append(KeepTogether([
            Paragraph("Late minutes over time", STYLE_H2),
            _line_chart(
                [d["date"][5:] for d in sampled],
                [("Late (min)", [d["late_min"] or 0 for d in sampled], DANGER)],
            ),
        ]))

    flow.append(Paragraph(f"Daily attendance log ({len(daily_rows)} days)", STYLE_H2))
    flow.append(Paragraph(
        "Every day in the period, with problem days highlighted: late arrival "
        "in red, left early in yellow (even on days the employee otherwise "
        "arrived on time), short shift (late AND left early the same day) in "
        "orange, and missing punch in purple.",
        STYLE_NOTE,
    ))
    flow.append(Spacer(1, 4))
    flow.append(_log_legend())
    flow.append(Spacer(1, 6))
    if daily_rows:
        header = ["Date", "Day", "Type", "Time in", "Time out", "Late (min)", "Early (min)"]
        rows = [_header_row(header)]
        for d in daily_rows:
            rows.append([d["date"], (d.get("day_name") or "")[:3], CODE_LABELS.get(d["code"], d["code"]),
                         d.get("time_in") or "—", d.get("time_out") or "—",
                         str(d["late_min"] or 0), str(d.get("early_min") or 0)])
        t = Table(rows, repeatRows=1, colWidths=[58, 28, 62, 52, 52, 52, 52])
        style = [
            ("BACKGROUND", (0, 0), (-1, 0), ACCENT),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTSIZE", (0, 0), (-1, -1), 8),
            ("GRID", (0, 0), (-1, -1), 0.5, BORDER),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]
        for i, d in enumerate(daily_rows, start=1):
            bg = _row_highlight(d)
            if bg:
                style.append(("BACKGROUND", (0, i), (-1, i), bg))
            elif i % 2 == 0:
                style.append(("BACKGROUND", (0, i), (-1, i), ROW_ALT))
        t.setStyle(TableStyle(style))
        flow.append(t)
    else:
        flow.append(Paragraph("No attendance data in this period.", STYLE_BODY))

    doc.build(flow, onFirstPage=_page_decorations, onLaterPages=_page_decorations)
    return buf.getvalue()