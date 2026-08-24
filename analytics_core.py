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
        SUM(CASE WHEN a.code='E' THEN 1 ELSE 0 END) AS early,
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
    {dept_filter}
    {company_filter}
    GROUP BY e.emp_no
"""


def cutoff(days: int) -> str:
    days = min(days, RETENTION_DAYS)
    return (datetime.date.today() - datetime.timedelta(days=days)).isoformat()


def employee_rows(days: int, dept: str | None = None, company: str | None = None):
    cut = cutoff(days)
    sql = EMP_AGG_SQL.format(
        dept_filter="AND e.dept = %s" if dept else "",
        company_filter="AND e.company = %s" if company else "",
    )
    params = [cut]
    if dept:
        params.append(dept)
    if company:
        params.append(company)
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
