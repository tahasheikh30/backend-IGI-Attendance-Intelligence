from collections.abc import Sequence

from app.core.database import Connection
from app.domain.stats import EmployeeStats, WeeklyHours, employee_stats_from_row, weekly_hours_from_row
from app.domain.trends import LATE_BUCKETS
from app.repositories.filters import EmployeeScope

# A day counts as "scheduled" unless it is a rest day or a holiday.
_SCHEDULED = "a.code NOT IN ('R','H')"

# Early leaves are counted by early_min > 0, NOT by code='E': a day that is both late and early
# is coded only 'L' (late takes precedence), so counting by code would drop every such day --
# which is most early departures, since the 09:15 grace period makes many early leavers late too.
_EMPLOYEE_AGGREGATE_SQL = f"""
    SELECT
        e.emp_no, e.name, e.dept, e.grade, e.company,
        SUM(CASE WHEN {_SCHEDULED} THEN 1 ELSE 0 END) AS scheduled,
        SUM(CASE WHEN a.code='L' THEN 1 ELSE 0 END) AS late,
        SUM(CASE WHEN a.early_min > 0 THEN 1 ELSE 0 END) AS early,
        SUM(CASE WHEN a.code='M' THEN 1 ELSE 0 END) AS missing,
        SUM(a.ot_min) AS ot_min_total,
        SUM(CASE WHEN a.ot_min > 0 THEN 1 ELSE 0 END) AS ot_days,
        AVG(CASE WHEN a.code='L' THEN a.late_min END) AS avg_late_min,
        -- Came late AND left early the same day: did not serve the full shift.
        SUM(CASE WHEN a.late_min > 0 AND a.early_min > 0 THEN 1 ELSE 0 END) AS short_shift,
        -- Came late but stayed into overtime: a very different situation from a short shift.
        SUM(CASE WHEN a.late_min > 0 AND a.ot_min > 0 THEN 1 ELSE 0 END) AS late_with_ot
    FROM attendance a JOIN employees e ON e.emp_no = a.emp_no
    WHERE a.date >= %s AND a.date <= %s
    {{extra_filter}}
    GROUP BY e.emp_no
"""  # nosec B608 -- only module constants are interpolated; no input reaches the SQL text

_LATE_BUCKET_COLUMNS = ",\n        ".join(
    f"COUNT(*) FILTER (WHERE a.code = 'L' AND COALESCE(a.late_min, 0) >= {low} "
    f"AND COALESCE(a.late_min, 0) < {high}) AS late_bucket_{i}"
    for i, (low, high, _) in enumerate(LATE_BUCKETS)
)

# Everything the analytics page needs, in ONE scan: per day (and weekday name) counts plus the
# lateness histogram. The weekly trend, day-of-week bars and heatmap are regroupings of these rows.
_DAILY_SUMMARY_SQL = f"""
    SELECT
        a.date, a.day_name,
        COUNT(*) FILTER (WHERE {_SCHEDULED}) AS scheduled,
        COUNT(*) FILTER (WHERE a.code = 'L') AS late,
        COUNT(*) FILTER (WHERE a.early_min > 0) AS early,
        COUNT(*) FILTER (WHERE a.code = 'M') AS missing,
        COALESCE(SUM(a.ot_min), 0) AS ot_min_total,
        {_LATE_BUCKET_COLUMNS}
    FROM attendance a JOIN employees e ON e.emp_no = a.emp_no
    WHERE a.date >= %s AND a.date <= %s
    {{extra_filter}}
    GROUP BY a.date, a.day_name
"""  # nosec B608 -- only module constants are interpolated; no input reaches the SQL text

# Time spent in the office per week, from clock-in/clock-out on days actually worked. A clock-out
# earlier than the clock-in means the shift crossed midnight, so 24h is added rather than going negative.
_TOTAL_HOURS = """
        SUM(
            (
                EXTRACT(EPOCH FROM a.time_out::time) - EXTRACT(EPOCH FROM a.time_in::time)
                + CASE WHEN a.time_out::time < a.time_in::time THEN 86400 ELSE 0 END
            ) / 3600.0
        ) AS total_hours
"""

_WORKED_DAY = """
      AND a.code NOT IN ('R', 'H', 'V', 'M')
      AND a.time_in IS NOT NULL AND a.time_out IS NOT NULL
"""

# Real ISO calendar weeks (Mon-Sun): used for a rolling "last N days" window.
_WEEKLY_HOURS_ISO_SQL = f"""
    SELECT
        to_char(a.date::date, 'IYYY-IW') AS wk,
        MIN(a.date::date) AS week_start,
        MAX(a.date::date) AS week_end,
        COUNT(*) AS days_present,
        {_TOTAL_HOURS}
    FROM attendance a
    WHERE a.emp_no = %s AND a.date >= %s AND a.date <= %s {_WORKED_DAY}
    GROUP BY wk
    ORDER BY wk
"""  # nosec B608 -- only module constants are interpolated; no input reaches the SQL text

# Fixed 7-day chunks counted from the pay period's own start (the 19th): 19-25, 26-1, ...
_WEEKLY_HOURS_PERIOD_SQL = f"""
    SELECT
        ((a.date::date - %s::date) / 7) AS wk,
        MIN(a.date::date) AS week_start,
        MAX(a.date::date) AS week_end,
        COUNT(*) AS days_present,
        {_TOTAL_HOURS}
    FROM attendance a
    WHERE a.emp_no = %s AND a.date >= %s AND a.date <= %s {_WORKED_DAY}
    GROUP BY wk
    ORDER BY wk
"""  # nosec B608 -- only module constants are interpolated; no input reaches the SQL text

_UPSERT_SQL = (
    "INSERT INTO attendance (emp_no, date, day_name, shift, shift_start, shift_end, "
    "time_in, time_out, late_min, early_min, ot_min, code, remarks, upload_batch_id) "
    "VALUES %s "
    "ON CONFLICT (emp_no, date) DO UPDATE SET "
    "day_name=EXCLUDED.day_name, shift=EXCLUDED.shift, shift_start=EXCLUDED.shift_start, "
    "shift_end=EXCLUDED.shift_end, time_in=EXCLUDED.time_in, time_out=EXCLUDED.time_out, "
    "late_min=EXCLUDED.late_min, early_min=EXCLUDED.early_min, ot_min=EXCLUDED.ot_min, "
    "code=EXCLUDED.code, remarks=EXCLUDED.remarks, upload_batch_id=EXCLUDED.upload_batch_id"
)


class AttendanceRepository:
    def __init__(self, conn: Connection) -> None:
        self._conn = conn

    def employee_stats(self, start: str, end: str, scope: EmployeeScope) -> list[EmployeeStats]:
        """Unscored stats for every employee in ``scope`` who has attendance in the inclusive date range."""
        if scope.matches_nothing:
            return []
        clause, params = scope.clause()
        rows = self._conn.query(_EMPLOYEE_AGGREGATE_SQL.format(extra_filter=clause), [start, end, *params])
        return [employee_stats_from_row(row) for row in rows]

    def daily_summary(self, start: str, end: str, scope: EmployeeScope) -> list[dict]:
        """Per (date, weekday name) counts and lateness histogram for ``scope`` (see ``AttendanceTrends``)."""
        if scope.matches_nothing:
            return []
        clause, params = scope.clause()
        return self._conn.query(_DAILY_SUMMARY_SQL.format(extra_filter=clause), [start, end, *params])

    def daily_rows(self, emp_no: str, start: str, end: str) -> list[dict]:
        """One employee's day-by-day log, oldest first."""
        return self._conn.query(
            "SELECT date, day_name, shift, time_in, time_out, late_min, early_min, ot_min, code, remarks "
            "FROM attendance WHERE emp_no = %s AND date >= %s AND date <= %s ORDER BY date",
            (emp_no, start, end),
        )

    def weekly_hours(self, emp_no: str, start: str, end: str, period_anchor: str | None = None) -> list[WeeklyHours]:
        """
        Hours in the office per week, oldest first. ``period_anchor`` (a pay period's start date)
        switches from real ISO calendar weeks to fixed 7-day chunks counted from that date.
        """
        if period_anchor:
            rows = self._conn.query(_WEEKLY_HOURS_PERIOD_SQL, (period_anchor, emp_no, start, end))
        else:
            rows = self._conn.query(_WEEKLY_HOURS_ISO_SQL, (emp_no, start, end))
        return [weekly_hours_from_row(row) for row in rows]

    def upsert_many(self, records: Sequence[Sequence], batch_id: int) -> None:
        """Insert or update days given as 13-field tuples (see ``AttendanceExportParser``), tagged with ``batch_id``."""
        self._conn.execute_values(_UPSERT_SQL, [(*record, batch_id) for record in records], page_size=500)

    def delete_by_batch(self, batch_id: int) -> int:
        """Delete the days this upload still owns; returns how many."""
        return self._conn.run("DELETE FROM attendance WHERE upload_batch_id = %s", (batch_id,))
