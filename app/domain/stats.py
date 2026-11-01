"""
Per-employee attendance statistics, and summaries over a group of them.

``EmployeeStats`` is the JSON shape the API returns for one employee (camelCase because
the frontend reads it directly). It is a TypedDict: documented and type-checkable, with
no conversion step between the query and the response.
"""

from collections.abc import Callable, Iterable, Mapping
from typing import Any, NotRequired, TypedDict


class EmployeeStats(TypedDict):
    empNo: str
    name: str
    dept: str
    grade: str | None
    company: str | None
    scheduled: int
    late: int
    latePct: float
    early: int
    earlyPct: float
    missing: int
    otHours: float
    otDays: int
    otPct: float
    avgLateMin: float
    shortShift: int
    lateWithOt: int
    # Added by AnomalyScorer.
    anomalyScore: NotRequired[float]
    flagged: NotRequired[bool]
    punctual: NotRequired[bool]


def _pct(part: int, whole: int) -> float:
    return round(100 * part / whole, 1) if whole else 0.0


def employee_stats_from_row(row: Mapping[str, Any]) -> EmployeeStats:
    """One row of the per-employee aggregate query -> the API's stats shape."""
    scheduled = row["scheduled"] or 0
    late = row["late"] or 0
    early = row["early"] or 0
    ot_days = row["ot_days"] or 0
    return {
        "empNo": row["emp_no"],
        "name": row["name"],
        "dept": row["dept"],
        "grade": row["grade"],
        "company": row["company"],
        "scheduled": scheduled,
        "late": late,
        "latePct": _pct(late, scheduled),
        "early": early,
        "earlyPct": _pct(early, scheduled),
        "missing": row["missing"] or 0,
        "otHours": round((row["ot_min_total"] or 0) / 60, 1),
        "otDays": ot_days,
        "otPct": _pct(ot_days, scheduled),
        # Postgres AVG() is a Decimal; cast so later float arithmetic cannot hit a type mismatch.
        "avgLateMin": round(float(row["avg_late_min"] or 0), 1),
        "shortShift": row["short_shift"] or 0,
        "lateWithOt": row["late_with_ot"] or 0,
    }


class WeeklyHours(TypedDict):
    weekStart: str
    weekEnd: str
    daysPresent: int
    totalHours: float
    avgHoursPerDay: float


def weekly_hours_from_row(row: Mapping[str, Any]) -> WeeklyHours:
    """One row of the weekly-hours query -> the API's shape (hours to one decimal place)."""
    total_hours = round(float(row["total_hours"] or 0), 1)
    days_present = row["days_present"] or 0
    return {
        "weekStart": row["week_start"].isoformat(),
        "weekEnd": row["week_end"].isoformat(),
        "daysPresent": days_present,
        "totalHours": total_hours,
        "avgHoursPerDay": round(total_hours / days_present, 1) if days_present else 0.0,
    }


class Cohort:
    """A group of employees' stats with the totals and averages every view reports."""

    def __init__(self, employees: Iterable[EmployeeStats]) -> None:
        self.employees: list[EmployeeStats] = list(employees)

    def __len__(self) -> int:
        return len(self.employees)

    def total(self, field: str) -> Any:
        return sum(e[field] for e in self.employees)

    def mean(self, field: str) -> float:
        """Average of a field, to one decimal place (an empty cohort averages to 0, not an error)."""
        return round(self.total(field) / (len(self.employees) or 1), 1)

    def count(self, predicate: Callable[[EmployeeStats], bool]) -> int:
        return sum(1 for e in self.employees if predicate(e))

    def count_true(self, field: str) -> int:
        return self.count(lambda e: bool(e[field]))


class DepartmentTotals:
    """Running totals for one department, built up employee by employee."""

    __slots__ = ("dept", "employees", "late", "early", "missing", "scheduled", "ot_hours", "ot_days")

    def __init__(self, dept: str) -> None:
        self.dept = dept
        self.employees = 0
        self.late = 0
        self.early = 0
        self.missing = 0
        self.scheduled = 0
        self.ot_hours = 0.0
        self.ot_days = 0

    def add(self, e: EmployeeStats) -> None:
        self.employees += 1
        self.late += e["late"]
        self.early += e["early"]
        self.missing += e["missing"]
        self.scheduled += e["scheduled"]
        self.ot_hours += e["otHours"]
        self.ot_days += e["otDays"]

    def pct(self, count: int) -> float:
        """``count`` as a percentage of this department's scheduled days."""
        return round(100 * count / (self.scheduled or 1), 1)


def totals_by_department(employees: Iterable[EmployeeStats]) -> list[DepartmentTotals]:
    """One DepartmentTotals per department, in order of first appearance."""
    groups: dict[str, DepartmentTotals] = {}
    for e in employees:
        groups.setdefault(e["dept"], DepartmentTotals(e["dept"])).add(e)
    return list(groups.values())
