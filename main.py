import datetime
import os
import tempfile

from fastapi import FastAPI, UploadFile, File, HTTPException
from fastapi.middleware.cors import CORSMiddleware

from db import init_db, get_conn, RETENTION_DAYS
from ingest import ingest_file

app = FastAPI(title="Attendance Intelligence API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

init_db()


def _cutoff(days: int) -> str:
    days = min(days, RETENTION_DAYS)
    return (datetime.date.today() - datetime.timedelta(days=days)).isoformat()


EMP_AGG_SQL = """
    SELECT
        e.emp_no, e.name, e.dept, e.grade,
        SUM(CASE WHEN a.code NOT IN ('R','H') THEN 1 ELSE 0 END) AS scheduled,
        SUM(CASE WHEN a.code='L' THEN 1 ELSE 0 END) AS late,
        SUM(CASE WHEN a.code='E' THEN 1 ELSE 0 END) AS early,
        SUM(CASE WHEN a.code='M' THEN 1 ELSE 0 END) AS missing,
        SUM(a.ot_min) AS ot_min_total,
        AVG(CASE WHEN a.code='L' THEN a.late_min END) AS avg_late_min
    FROM attendance a JOIN employees e ON e.emp_no = a.emp_no
    WHERE a.date >= ?
    {dept_filter}
    GROUP BY e.emp_no
"""


def _employee_rows(days: int, dept: str | None = None):
    cutoff = _cutoff(days)
    sql = EMP_AGG_SQL.format(dept_filter="AND e.dept = ?" if dept else "")
    params = (cutoff, dept) if dept else (cutoff,)
    with get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()

    out = []
    for r in rows:
        scheduled = r["scheduled"] or 0
        late = r["late"] or 0
        early = r["early"] or 0
        missing = r["missing"] or 0
        ot_hours = round((r["ot_min_total"] or 0) / 60, 1)
        late_pct = round(100 * late / scheduled, 1) if scheduled else 0.0
        early_pct = round(100 * early / scheduled, 1) if scheduled else 0.0
        out.append({
            "empNo": r["emp_no"], "name": r["name"], "dept": r["dept"], "grade": r["grade"],
            "scheduled": scheduled, "late": late, "latePct": late_pct,
            "early": early, "earlyPct": early_pct, "missing": missing,
            "otHours": ot_hours, "avgLateMin": round(r["avg_late_min"] or 0, 1),
        })
    return out


def _score_anomalies(emps):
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


@app.post("/api/upload")
async def upload(file: UploadFile = File(...)):
    if not file.filename.lower().endswith((".xlsx", ".xlsm")):
        raise HTTPException(400, "Please upload an .xlsx export from the attendance system")
    with tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx") as tmp:
        tmp.write(await file.read())
        tmp_path = tmp.name
    try:
        summary = ingest_file(tmp_path, file.filename)
    finally:
        os.unlink(tmp_path)
    return summary


@app.get("/api/uploads")
def list_uploads():
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM upload_batches ORDER BY id DESC").fetchall()
    return [dict(r) for r in rows]


@app.get("/api/overview")
def overview(days: int = 30):
    emps = _score_anomalies(_employee_rows(days))
    depts = {}
    for e in emps:
        d = depts.setdefault(e["dept"], {"dept": e["dept"], "employees": 0, "late": 0, "early": 0,
                                          "missing": 0, "scheduled": 0, "otHours": 0.0})
        d["employees"] += 1
        d["late"] += e["late"]
        d["early"] += e["early"]
        d["missing"] += e["missing"]
        d["scheduled"] += e["scheduled"]
        d["otHours"] += e["otHours"]

    dept_summary = []
    for d in depts.values():
        sched = d["scheduled"] or 1
        dept_summary.append({
            "dept": d["dept"], "employees": d["employees"],
            "latePct": round(100 * d["late"] / sched, 1),
            "earlyPct": round(100 * d["early"] / sched, 1),
            "anomalyPct": round(100 * d["missing"] / sched, 1),
            "avgOtHrs": round(d["otHours"] / d["employees"], 1),
        })
    dept_summary.sort(key=lambda x: -x["latePct"])

    n = len(emps) or 1
    kpis = {
        "totalEmployees": len(emps),
        "avgLatePct": round(sum(e["latePct"] for e in emps) / n, 1),
        "chronicLate": sum(1 for e in emps if e["latePct"] >= 60),
        "avgOtHours": round(sum(e["otHours"] for e in emps) / n, 1),
        "totalMissing": sum(e["missing"] for e in emps),
        "flagged": sum(1 for e in emps if e["flagged"]),
    }
    return {"kpis": kpis, "departments": dept_summary, "topFlagged": emps[:10], "windowDays": days}


@app.get("/api/departments")
def list_departments():
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT dept, COUNT(*) as employees FROM employees GROUP BY dept ORDER BY dept"
        ).fetchall()
    return [dict(r) for r in rows]


@app.get("/api/departments/{dept}")
def department_detail(dept: str, days: int = 30):
    emps = _score_anomalies(_employee_rows(days, dept))
    if not emps:
        raise HTTPException(404, f"No data for department '{dept}' in this window")
    n = len(emps)
    kpis = {
        "employees": n,
        "avgLatePct": round(sum(e["latePct"] for e in emps) / n, 1),
        "avgEarlyPct": round(sum(e["earlyPct"] for e in emps) / n, 1),
        "avgOtHours": round(sum(e["otHours"] for e in emps) / n, 1),
        "totalMissing": sum(e["missing"] for e in emps),
        "flagged": sum(1 for e in emps if e["flagged"]),
    }
    return {"dept": dept, "kpis": kpis, "employees": emps, "windowDays": days}


@app.get("/api/employees/{emp_no}")
def employee_detail(emp_no: str, days: int = 365):
    cutoff = _cutoff(days)
    with get_conn() as conn:
        emp = conn.execute("SELECT * FROM employees WHERE emp_no = ?", (emp_no,)).fetchone()
        if not emp:
            raise HTTPException(404, "Employee not found")
        daily = conn.execute(
            "SELECT date, day_name, shift, time_in, time_out, late_min, ot_min, code, remarks "
            "FROM attendance WHERE emp_no = ? AND date >= ? ORDER BY date", (emp_no, cutoff)
        ).fetchall()

    stats_row = _employee_rows(days, emp["dept"])
    my_stats = next((e for e in stats_row if e["empNo"] == emp_no), None)

    return {
        "empNo": emp_no, "name": emp["name"], "dept": emp["dept"], "grade": emp["grade"],
        "status": emp["status"],
        "stats": my_stats,
        "days": [dict(d) for d in daily],
    }
