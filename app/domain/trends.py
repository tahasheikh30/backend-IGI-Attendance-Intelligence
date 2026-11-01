"""
The charts on the analytics page, built from one pass of per-day totals.

The repository returns one row per (date, weekday name) with the day's counts already
summed. Every chart here is a regrouping of those few hundred rows at most, so the weekly
trend, the day-of-week bars, the late-minutes histogram and the heatmap no longer each
rescan the attendance table.
"""

import datetime
from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

WEEKDAY_ORDER = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

# (lower bound inclusive, upper bound exclusive, label) in minutes late.
LATE_BUCKETS: tuple[tuple[int, int, str], ...] = (
    (0, 15, "0-15m"),
    (15, 30, "15-30m"),
    (30, 60, "30-60m"),
    (60, 120, "1-2h"),
    (120, 10_000, "2h+"),
)

_COUNT_FIELDS = ("scheduled", "late", "early", "missing", "ot_min_total")


def _pct(part: int, whole: int) -> float:
    return round(100 * (part or 0) / (whole or 1), 1)


class AttendanceTrends:
    def __init__(self, day_rows: Sequence[Mapping[str, Any]]) -> None:
        """``day_rows``: one mapping per (date, day_name) with the integer fields
        scheduled, late, early, missing, ot_min_total and late_bucket_0..late_bucket_N."""
        self._rows = day_rows

    def _sum_by(self, key) -> dict[Any, dict[str, Any]]:
        """Sum the count fields of every row sharing ``key(row)``, remembering the earliest date."""
        groups: dict[Any, dict[str, Any]] = defaultdict(lambda: {**dict.fromkeys(_COUNT_FIELDS, 0), "date": None})
        for row in self._rows:
            group = groups[key(row)]
            for field in _COUNT_FIELDS:
                group[field] += row[field] or 0
            if group["date"] is None or row["date"] < group["date"]:
                group["date"] = row["date"]
        return groups

    def weekly(self, period_anchor: str | None = None) -> list[dict]:
        """
        Totals per week, oldest first. Inside a company pay period the weeks are fixed 7-day
        chunks counted from the period's own start (so "week 1" is always its first 7 days);
        otherwise they are real ISO calendar weeks.
        """
        if period_anchor:
            anchor = datetime.date.fromisoformat(period_anchor)

            def week_of(row):
                return (datetime.date.fromisoformat(row["date"]) - anchor).days // 7
        else:

            def week_of(row):
                return datetime.date.fromisoformat(row["date"]).isocalendar()[:2]

        weeks = self._sum_by(week_of)
        return [
            {
                "week": w["date"],
                "latePct": _pct(w["late"], w["scheduled"]),
                "earlyPct": _pct(w["early"], w["scheduled"]),
                "missing": w["missing"],
                "otHours": round(w["ot_min_total"] / 60, 1),
            }
            for _, w in sorted(weeks.items())
        ]

    def day_of_week(self) -> list[dict]:
        """Late and early-leave rate by weekday, Monday first. Always seven entries."""
        by_day = self._sum_by(lambda row: row["day_name"])
        out = []
        for day in WEEKDAY_ORDER:
            totals = by_day.get(day)
            scheduled = totals["scheduled"] if totals else 0
            out.append(
                {
                    "day": day,
                    "shortDay": day[:3],
                    "latePct": _pct(totals["late"], scheduled) if totals else 0,
                    "earlyPct": _pct(totals["early"], scheduled) if totals else 0,
                    # Weekend bars usually rest on a small on-call group, so the real sample
                    # size travels with the percentage.
                    "scheduled": scheduled,
                }
            )
        return out

    def late_distribution(self) -> list[dict]:
        """How many late arrivals fall into each lateness band."""
        counts = [0] * len(LATE_BUCKETS)
        for row in self._rows:
            for i in range(len(LATE_BUCKETS)):
                counts[i] += row[f"late_bucket_{i}"] or 0
        return [{"bucket": label, "count": counts[i]} for i, (_, _, label) in enumerate(LATE_BUCKETS)]

    def daily_heatmap(self) -> list[dict]:
        """Late rate for every date in the window, oldest first."""
        days = self._sum_by(lambda row: row["date"])
        return [
            {
                "date": date,
                "latePct": _pct(d["late"], d["scheduled"]) if d["scheduled"] else 0,
                "scheduled": d["scheduled"],
            }
            for date, d in sorted(days.items())
        ]
