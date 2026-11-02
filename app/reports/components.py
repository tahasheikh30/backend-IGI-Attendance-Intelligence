"""
Reusable building blocks for the PDF reports: tables, charts and the daily-log legend.

Every value that comes from an uploaded spreadsheet (names, departments, companies) must pass
through ``escape`` before reaching a ``Paragraph``. ReportLab parses Paragraph text as a small
markup language (``<b>``, ``<font>``, ``<img src=...>``), so an unescaped value could inject
markup, break rendering, or, via ``<img src="http://...">``, make this server fetch a URL while
building the PDF. Plain-string table cells are NOT parsed as markup, so only Paragraph text needs it.
"""

from collections.abc import Mapping, Sequence
from typing import Any
from xml.sax.saxutils import escape  # nosec B406 -- only escapes text for ReportLab markup; nothing is parsed

from reportlab.graphics.charts.barcharts import VerticalBarChart
from reportlab.graphics.charts.linecharts import HorizontalLineChart
from reportlab.graphics.shapes import Drawing
from reportlab.lib import colors
from reportlab.platypus import Paragraph, Table, TableStyle

from app.reports import theme

__all__ = [
    "escape",
    "header_row",
    "kpi_table",
    "styled_table",
    "bar_chart",
    "line_chart",
    "log_legend",
    "row_highlight",
]


def header_row(labels: Sequence[str]) -> list[Paragraph]:
    return [Paragraph(label, theme.TABLE_HEADER) for label in labels]


def kpi_table(pairs: Sequence[tuple[str, Any]]) -> Table:
    """(label, value) pairs as a two-column grid: the label, then the value in bold."""
    rows = [[Paragraph(label, theme.NOTE), Paragraph(f"<b>{escape(str(value))}</b>", theme.BODY)] for label, value in pairs]
    table = Table(rows, colWidths=[None, None])
    table.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
    return table


def styled_table(
    header: Sequence[str],
    body: Sequence[Sequence[str]],
    col_widths: Sequence[float],
    *,
    font_size: float = 8,
    padding: float = 4,
    row_backgrounds: Mapping[int, Any] | None = None,
    extra_style: Sequence[tuple] = (),
    repeat_header: bool = True,
    zebra: bool = True,
) -> Table:
    """
    A table with the report look: accent header row, light grid, optional zebra striping.

    ``row_backgrounds`` maps a body row number (1-based) to a colour that replaces the zebra stripe.
    """
    rows = [header_row(header), *body]
    table = Table(rows, repeatRows=1 if repeat_header else 0, colWidths=list(col_widths))
    style: list[tuple] = [
        ("BACKGROUND", (0, 0), (-1, 0), theme.ACCENT),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTSIZE", (0, 1), (-1, -1), font_size),
        ("GRID", (0, 0), (-1, -1), 0.5, theme.BORDER),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), padding),
        ("BOTTOMPADDING", (0, 0), (-1, -1), padding),
    ]
    overrides = row_backgrounds or {}
    for i in range(1, len(rows)):
        if i in overrides:
            style.append(("BACKGROUND", (0, i), (-1, i), overrides[i]))
        elif zebra and i % 2 == 0:
            style.append(("BACKGROUND", (0, i), (-1, i), theme.ROW_ALT))
    style.extend(extra_style)
    table.setStyle(TableStyle(style))
    return table


def bar_chart(labels: Sequence[str], values: Sequence[float], width=460, height=160, max_val=100, color=theme.ACCENT):
    drawing = Drawing(width, height)
    chart = VerticalBarChart()
    chart.x, chart.y = 35, 20
    chart.width, chart.height = width - 55, height - 40
    chart.data = [list(values)]
    chart.categoryAxis.categoryNames = list(labels)
    chart.categoryAxis.labels.fontSize = 6.5
    chart.categoryAxis.labels.angle = 30
    chart.categoryAxis.labels.dy = -8
    chart.valueAxis.valueMin = 0
    chart.valueAxis.valueMax = max_val
    chart.valueAxis.labels.fontSize = 7
    chart.bars[0].fillColor = color
    chart.barWidth = 6
    drawing.add(chart)
    return drawing


def line_chart(labels: Sequence[str], series: Sequence[tuple[str, Sequence[float], Any]], width=460, height=150):
    """``series``: (name, values, colour) per line."""
    drawing = Drawing(width, height)
    chart = HorizontalLineChart()
    chart.x, chart.y = 35, 25
    chart.width, chart.height = width - 55, height - 50
    chart.data = [list(values) for _, values, _ in series]
    chart.categoryAxis.categoryNames = list(labels)
    chart.categoryAxis.labels.fontSize = 6
    chart.categoryAxis.labels.angle = 30
    chart.categoryAxis.labels.dy = -8
    chart.valueAxis.labels.fontSize = 7
    highest = max((max(values) for _, values, _ in series if values), default=1)
    chart.valueAxis.valueMin = 0
    chart.valueAxis.valueMax = max(highest * 1.2, 1)
    for i, (_, _, color) in enumerate(series):
        chart.lines[i].strokeColor = color
        chart.lines[i].strokeWidth = 1.6
    drawing.add(chart)
    return drawing


def row_highlight(day: Mapping[str, Any]):
    """
    Background colour for one day of the attendance log, or None for an ordinary day. Judged from
    the minutes themselves, not the day's code: a day both late and early is coded only 'L', which
    would hide the early departure. Priority: short shift > late > early > missing punch.
    """
    late = (day.get("late_min") or 0) > 0
    early = (day.get("early_min") or 0) > 0
    if late and early:
        return theme.SHORT_SHIFT_BG
    if late:
        return theme.LATE_BG
    if early:
        return theme.EARLY_BG
    if day.get("code") == "M":
        return theme.MISSING_BG
    return None


def log_legend() -> Table:
    table = Table([["", "Late", "", "Early leave", "", "Short shift", "", "Missing punch"]], colWidths=[10, 42, 10, 68, 10, 68, 10, 82])
    style: list[tuple] = [
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("TEXTCOLOR", (0, 0), (-1, -1), theme.MUTED),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]
    for column, color in enumerate((theme.LATE_BG, theme.EARLY_BG, theme.SHORT_SHIFT_BG, theme.MISSING_BG)):
        swatch = column * 2
        style.append(("BACKGROUND", (swatch, 0), (swatch, 0), color))
        style.append(("GRID", (swatch, 0), (swatch, 0), 0.5, theme.BORDER))
    table.setStyle(TableStyle(style))
    return table
