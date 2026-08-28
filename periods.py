"""
The company's attendance/payroll period runs from the 19th of one month
through the 18th of the next (e.g. 19 Aug - 18 Sep) -- NOT a calendar
month. Selecting a period is an alternative to the existing rolling
"last N days" window, not a replacement for it: both are just two ways
to pick a (start, end) date range, and every query/report ultimately
filters on that range (see analytics_core.resolve_window).

A period is identified by a `period_key` string 'YYYY-MM', naming the
month whose 19th OPENS the period -- e.g. '2026-08' means
2026-08-19 .. 2026-09-18.
"""

import datetime

PERIOD_START_DAY = 19


def period_bounds(period_key: str) -> tuple[str, str]:
    """'2026-08' -> ('2026-08-19', '2026-09-18')."""
    try:
        year, month = (int(p) for p in period_key.split("-"))
        start = datetime.date(year, month, PERIOD_START_DAY)
    except (ValueError, TypeError):
        raise ValueError(f"Invalid period key: {period_key!r} (expected 'YYYY-MM')")
    end_year, end_month = (year, month + 1) if month < 12 else (year + 1, 1)
    end = datetime.date(end_year, end_month, PERIOD_START_DAY - 1)
    return start.isoformat(), end.isoformat()


def period_key_for(d: datetime.date) -> str:
    """Which period a given calendar date falls in."""
    if d.day >= PERIOD_START_DAY:
        return f"{d.year:04d}-{d.month:02d}"
    prev_month_last_day = d.replace(day=1) - datetime.timedelta(days=1)
    return f"{prev_month_last_day.year:04d}-{prev_month_last_day.month:02d}"


def current_period_key() -> str:
    return period_key_for(datetime.date.today())


def period_label(period_key: str) -> str:
    start, end = period_bounds(period_key)
    s, e = datetime.date.fromisoformat(start), datetime.date.fromisoformat(end)
    return f"{s:%d %b} \u2013 {e:%d %b %Y}"


def list_periods(count: int = 15) -> list[dict]:
    """Most-recent-first list of the last `count` periods (including the
    current, possibly still-in-progress one) -- powers the period picker
    dropdown so people can browse back through prior 19th-18th cycles."""
    year, month = (int(p) for p in current_period_key().split("-"))
    out = []
    for _ in range(count):
        key = f"{year:04d}-{month:02d}"
        start, end = period_bounds(key)
        out.append({"key": key, "label": period_label(key), "start": start, "end": end})
        month -= 1
        if month == 0:
            month, year = 12, year - 1
    return out
