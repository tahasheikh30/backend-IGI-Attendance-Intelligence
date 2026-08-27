"""
Aggregation logic shared between the JSON API (main.py) and the PDF report
generator (reports.py). Pulled out on its own so reports.py can reuse the
exact same numbers the dashboard shows, without main.py and reports.py
importing each other.
"""

import datetime
from db import get_conn, RETENTION_DAYS

WEEKDAY_ORDER = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

EMP_AGG_SQL = """
    SELECT
        e.emp_no, e.name, e.dept, e.grade, e.company,
        SUM(CASE WHEN a.code NOT IN ('R','H') THEN 1 ELSE 0 END) AS scheduled,
        SUM(CASE WHEN a.code='L' THEN 1 ELSE 0 END) AS late,
        -- Early leaves are counted by early_min > 0, not by code='E'.
        -- A day that is both late and early only ever gets code='L'
        -- (late takes precedence in ingest.py's classification), so
        -- counting by code alone silently drops every day someone was
        -- both late AND left early -- which is most early departures
        -- in practice, since the 09:15 grace period means a lot of
        -- people who leave early are also marked late that day.
        SUM(CASE WHEN a.early_min > 0 THEN 1 ELSE 0 END) AS early,
        SUM(CASE WHEN a.code='M' THEN 1 ELSE 0 END) AS missing,
        SUM(a.ot_min) AS ot_min_total,
        SUM(CASE WHEN a.ot_min > 0 THEN 1 ELSE 0 END) AS ot_days,
        AVG(CASE WHEN a.code='L' THEN a.late_min END) AS avg_late_min,
        -- Came late AND left early on the same day -- didn't serve the
        -- full shift, distinct from "late" or "early" alone.
        SUM(CASE WHEN a.late_min > 0 AND a.early_min > 0 THEN 1 ELSE 0 END) AS short_shift,
        -- Came late but stayed into overtime -- often a very different
        -- situation from a short shift, worth telling apart from it.
        SUM(CASE WHEN a.late_min > 0 AND a.ot_min > 0 THEN 1 ELSE 0 END) AS late_with_ot
    FROM attendance a JOIN employees e ON e.emp_no = a.emp_no
    WHERE a.date >= %s
    {extra_filter}
    GROUP BY e.emp_no
"""


def cutoff(days: int) -> str:
    days = min(days, RETENTION_DAYS)
    return (datetime.date.today() - datetime.timedelta(days=days)).isoformat()


def employee_rows(days: int, dept: str | None = None, company: str | None = None,
                   dept_scope: list[tuple[str, str]] | None = None,
                   company_scope: list[str] | None = None):
    """
    dept/company: the existing single-department, single-company filters
    used by admin-facing drill-downs (department page, employee page).

    dept_scope: a manager's exact (company, dept) grants -- see
    user_department_access. An empty list correctly returns no rows
    rather than falling back to "everything".

    company_scope: an HOD's granted companies -- see user_company_access.
    Unlike dept_scope, this matches EVERY department within those
    companies, including ones added by a later upload. Also returns no
    rows for an empty list.

    At most one of dept_scope/company_scope should be passed (mutually
    exclusive with each other and with dept/company); auth.py's
    dept_scope_for/company_scope_for helpers already guarantee this by
    construction, since a user's role determines exactly which one (if
    either) is non-None.
    """
    cut = cutoff(days)
    params = [cut]

    if dept_scope is not None:
        if not dept_scope:
            return []
        clause = " OR ".join(["(e.company = %s AND e.dept = %s)"] * len(dept_scope))
        extra_filter = f"AND ({clause})"
        for c, d in dept_scope:
            params.extend([c or "", d])
    elif company_scope is not None:
        if not company_scope:
            return []
        placeholders = ", ".join(["%s"] * len(company_scope))
        extra_filter = f"AND e.company IN ({placeholders})"
        params.extend(company_scope)
    else:
        parts = []
        if dept:
            parts.append("e.dept = %s")
            params.append(dept)
        if company:
            parts.append("e.company = %s")
            params.append(company)
        extra_filter = ("AND " + " AND ".join(parts)) if parts else ""

    sql = EMP_AGG_SQL.format(extra_filter=extra_filter)
    with get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()

    out = []
    for r in rows:
        scheduled = r["scheduled"] or 0
        late = r["late"] or 0
        early = r["early"] or 0
        missing = r["missing"] or 0
        ot_hours = round((r["ot_min_total"] or 0) / 60, 1)
        ot_days = r["ot_days"] or 0
        late_pct = round(100 * late / scheduled, 1) if scheduled else 0.0
        early_pct = round(100 * early / scheduled, 1) if scheduled else 0.0
        out.append({
            "empNo": r["emp_no"], "name": r["name"], "dept": r["dept"], "grade": r["grade"],
            "company": r["company"],
            "scheduled": scheduled, "late": late, "latePct": late_pct,
            "early": early, "earlyPct": early_pct, "missing": missing,
            "otHours": ot_hours, "otDays": ot_days,
            "otPct": round(100 * ot_days / scheduled, 1) if scheduled else 0.0,
            # Postgres' AVG() returns a Decimal, not a float (SQLite returns
            # float) -- cast explicitly so downstream arithmetic (e.g.
            # score_anomalies adding this to a float score) doesn't blow up
            # on a Decimal/float type mismatch.
            "avgLateMin": round(float(r["avg_late_min"] or 0), 1),
            "shortShift": r["short_shift"] or 0,
            "lateWithOt": r["late_with_ot"] or 0,
        })
    return out


# Per-employee, per-ISO-week total time spent in office, derived from
# time_in/time_out on each day actually worked (excludes rest days,
# holidays, leave, and missing punches -- there's no in/out to measure on
# those). A day whose time_out clock value is earlier than time_in is
# treated as spanning midnight (+24h) rather than as negative hours.
WEEKLY_HOURS_SQL = """
    SELECT
        to_char(a.date::date, 'IYYY-IW') AS wk,
        MIN(a.date::date) AS week_start,
        MAX(a.date::date) AS week_end,
        COUNT(*) AS days_present,
        SUM(
            EXTRACT(EPOCH FROM (
                CASE WHEN a.time_out::time < a.time_in::time
                     THEN a.time_out::time + INTERVAL '24 hours'
                     ELSE a.time_out::time END
                - a.time_in::time
            )) / 3600.0
        ) AS total_hours
    FROM attendance a
    WHERE a.emp_no = %s AND a.date >= %s
      AND a.code NOT IN ('R', 'H', 'V', 'M')
      AND a.time_in IS NOT NULL AND a.time_out IS NOT NULL
    GROUP BY wk
    ORDER BY wk
"""


def employee_weekly_hours(emp_no: str, days: int):
    """Returns one row per ISO week the employee has clocked in/out data
    for, most recent last: {weekStart, weekEnd, daysPresent, totalHours,
    avgHoursPerDay}. Used both by the employee drawer and the employee
    PDF report so they always show the same numbers."""
    cut = cutoff(days)
    with get_conn() as conn:
        rows = conn.execute(WEEKLY_HOURS_SQL, (emp_no, cut)).fetchall()

    out = []
    for r in rows:
        total_hours = round(float(r["total_hours"] or 0), 1)
        days_present = r["days_present"] or 0
        out.append({
            "weekStart": r["week_start"].isoformat(),
            "weekEnd": r["week_end"].isoformat(),
            "daysPresent": days_present,
            "totalHours": total_hours,
            "avgHoursPerDay": round(total_hours / days_present, 1) if days_present else 0.0,
        })
    return out


def score_anomalies(emps):
    if not emps:
        return emps
    avg_late = sum(e["latePct"] for e in emps) / len(emps)
    for e in emps:
        score = (e["latePct"] - avg_late) + e["missing"] * 10 + e["shortShift"] * 5
        if e["late"] > 5:
            score += e["avgLateMin"] / 10
        e["anomalyScore"] = round(score, 1)
        e["flagged"] = e["latePct"] >= 50 or e["missing"] >= 4 or e["shortShift"] >= 3
        # Punctual: never late and no missing punches, with a real sample
        # size behind it (scheduled >= 5) so one lucky week doesn't earn
        # the badge. late == 0 already implies shortShift == 0 too, since
        # a short shift requires a late arrival by definition.
        e["punctual"] = e["scheduled"] >= 5 and e["late"] == 0 and e["missing"] == 0
    return sorted(emps, key=lambda x: -x["anomalyScore"])
