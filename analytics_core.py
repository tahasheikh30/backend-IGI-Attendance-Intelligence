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
        e.emp_no, e.name, e.dept, e.grade,
        SUM(CASE WHEN a.code NOT IN ('R','H') THEN 1 ELSE 0 END) AS scheduled,
        SUM(CASE WHEN a.code='L' THEN 1 ELSE 0 END) AS late,
        SUM(CASE WHEN a.code='E' THEN 1 ELSE 0 END) AS early,
        SUM(CASE WHEN a.code='M' THEN 1 ELSE 0 END) AS missing,
        SUM(a.ot_min) AS ot_min_total,
        SUM(CASE WHEN a.ot_min > 0 THEN 1 ELSE 0 END) AS ot_days,
        AVG(CASE WHEN a.code='L' THEN a.late_min END) AS avg_late_min
    FROM attendance a JOIN employees e ON e.emp_no = a.emp_no
    WHERE a.date >= %s
    {dept_filter}
    GROUP BY e.emp_no
"""


def cutoff(days: int) -> str:
    days = min(days, RETENTION_DAYS)
    return (datetime.date.today() - datetime.timedelta(days=days)).isoformat()


def employee_rows(days: int, dept: str | None = None):
    cut = cutoff(days)
    sql = EMP_AGG_SQL.format(dept_filter="AND e.dept = %s" if dept else "")
    params = (cut, dept) if dept else (cut,)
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
            "scheduled": scheduled, "late": late, "latePct": late_pct,
            "early": early, "earlyPct": early_pct, "missing": missing,
            "otHours": ot_hours, "otDays": ot_days,
            "otPct": round(100 * ot_days / scheduled, 1) if scheduled else 0.0,
            # Postgres' AVG() returns a Decimal, not a float (SQLite returns
            # float) -- cast explicitly so downstream arithmetic (e.g.
            # score_anomalies adding this to a float score) doesn't blow up
            # on a Decimal/float type mismatch.
            "avgLateMin": round(float(r["avg_late_min"] or 0), 1),
        })
    return out


def score_anomalies(emps):
    if not emps:
        return emps
    avg_late = sum(e["latePct"] for e in emps) / len(emps)
    for e in emps:
        score = (e["latePct"] - avg_late) + e["missing"] * 10
        if e["late"] > 5:
            score += e["avgLateMin"] / 10
        e["anomalyScore"] = round(score, 1)
        e["flagged"] = e["latePct"] >= 50 or e["missing"] >= 4
    return sorted(emps, key=lambda x: -x["anomalyScore"])
