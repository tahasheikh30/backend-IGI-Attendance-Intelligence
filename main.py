import os
import re
import logging
import tempfile
import datetime

from fastapi import FastAPI, UploadFile, File, HTTPException, Response, Depends, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from pydantic import BaseModel

from db import init_db, get_conn
from ingest import ingest_file
import analytics_core as ac
import periods as period_lib
import reports
import auth
from security import SecurityHeadersMiddleware, RateLimitMiddleware

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("attendance-api")

app = FastAPI(title="Attendance Intelligence API")


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    # Anything that reaches here is a bug, not an expected error path --
    # expected errors (bad input, missing records, auth failures) already
    # raise HTTPException with a clear message elsewhere and never land
    # here, since FastAPI dispatches those to its own more specific
    # handler first. This is only the catch-all for genuine unhandled
    # exceptions, so the client never sees a stack trace or internal path.
    logger.exception("Unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse(status_code=500, content={"detail": "Something went wrong. Please try again."})

# CORS_ORIGINS is a comma-separated list of allowed frontend origins, e.g.
# "https://your-app.vercel.app,https://your-app-git-main.vercel.app".
# Defaults to "*" so local dev and first deploys work with zero config —
# tighten this to your real Vercel domain(s) once you have them, since a
# wildcard origin means any website can call this API from a browser.
_origins_env = os.environ.get("CORS_ORIGINS", "*")
_origins = ["*"] if _origins_env.strip() == "*" else [o.strip() for o in _origins_env.split(",") if o.strip()]
if _origins == ["*"]:
    logger.warning(
        "CORS_ORIGINS is not set -- allowing requests from any origin. "
        "Set CORS_ORIGINS to your frontend's real domain(s) before this "
        "handles production traffic."
    )

class CatchAllErrorMiddleware(BaseHTTPMiddleware):
    """Turns an unexpected exception into the generic 500 INSIDE the other middleware, so that response still gets
    the security headers and the CORS headers (Starlette's own handler for Exception runs outside all of them,
    which makes a browser report a network error instead of showing the message)."""
    async def dispatch(self, request, call_next):
        try:
            return await call_next(request)
        except Exception:
            logger.exception("Unhandled error on %s %s", request.method, request.url.path)
            return JSONResponse(status_code=500, content={"detail": "Something went wrong. Please try again."})


# Middleware order: add_middleware() stacks outward-in, so the LAST one
# added is the OUTERMOST -- the first to see a request, the last to touch
# a response. CORS is added last so it wraps everything (including error
# responses from the handlers above), and always gets to answer preflight
# OPTIONS requests and attach Access-Control-* headers.
app.add_middleware(CatchAllErrorMiddleware)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(RateLimitMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)

init_db()


@app.get("/api/health")
def health():
    """Used by Railway/Render health checks to confirm the app booted."""
    return {"status": "ok"}


class LoginRequest(BaseModel):
    username: str
    password: str


@app.post("/api/auth/login")
def login(body: LoginRequest, request: Request):
    token = auth.login(request, body.username, body.password)
    return {"access_token": token, "token_type": "bearer"}


@app.get("/api/me")
def me(user: dict = Depends(auth.get_current_user)):
    """Lets the frontend know who's logged in and what they can see --
    called once after login/refresh so the UI can hide admin-only nav
    (upload, user management) and the company switcher for managers."""
    return user


def _window(days, period):
    try:
        return ac.resolve_window(days, period)
    except ValueError as e:
        raise HTTPException(400, str(e))


def _peer_stats(emp, window):
    """Scores for the employee's own department IN THEIR OWN COMPANY, the same population the department page
    ranks them against (department names repeat across companies)."""
    if emp["company"]:
        rows = ac.employee_rows(window["start"], window["end"], emp["dept"], emp["company"])
    else:
        rows = ac.employee_rows(window["start"], window["end"], dept_scope=[("", emp["dept"])])
    return ac.score_anomalies(rows)


MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # 25MB -- generous for an attendance export, guards against abuse


@app.post("/api/upload")
async def upload(file: UploadFile = File(...), user: dict = Depends(auth.require_admin)):
    if not file.filename.lower().endswith((".xlsx", ".xlsm")):
        raise HTTPException(400, "Please upload an .xlsx export from the attendance system")
    contents = await file.read()
    if len(contents) > MAX_UPLOAD_BYTES:
        raise HTTPException(400, "File is too large (max 25MB).")
    with tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx") as tmp:
        tmp.write(contents)
        tmp_path = tmp.name
    try:
        summary = ingest_file(tmp_path, file.filename)
    except ValueError as e:
        # Raised by ingest.py when the spreadsheet is missing columns it
        # needs (e.g. a differently-shaped export) -- surface this as a
        # clear 400 with the actual reason, instead of a generic 500.
        raise HTTPException(400, str(e))
    finally:
        os.unlink(tmp_path)
    return summary


@app.get("/api/uploads")
def list_uploads(user: dict = Depends(auth.require_admin)):
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM upload_batches ORDER BY id DESC").fetchall()
    return [dict(r) for r in rows]


@app.delete("/api/uploads/{batch_id}")
def delete_upload(batch_id: int, user: dict = Depends(auth.require_admin)):
    """
    Deletes the upload history entry AND any attendance rows still
    attributed to it. Because ingestion upserts by (emp_no, date), a row's
    upload_batch_id reflects whichever upload MOST RECENTLY touched it --
    so if a later upload already overwrote a date this batch also touched,
    that row now belongs to the later batch and is correctly left alone
    here. This only removes what this specific upload still "owns".
    """
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM attendance WHERE upload_batch_id = %s", (batch_id,))
        attendance_deleted = cur.rowcount
        cur.close()

        cur2 = conn.execute("DELETE FROM upload_batches WHERE id = %s", (batch_id,))
        batch_deleted = cur2.rowcount
        cur2.close()

    if batch_deleted == 0:
        raise HTTPException(404, "Upload record not found")
    return {"deleted": batch_id, "attendance_rows_deleted": attendance_deleted}


@app.get("/api/periods")
def list_periods(user: dict = Depends(auth.get_current_user)):
    """Recent 19th-18th company periods, most recent (current, possibly
    still in progress) first -- powers the period picker dropdown as an
    alternative to the rolling day-count chips. Open to any logged-in
    user since the periods themselves (unlike the data inside them)
    aren't scoped -- everyone picks from the same calendar."""
    return period_lib.list_periods()


@app.get("/api/overview")
def overview(days: int = 30, period: str | None = None, company: str | None = None,
             user: dict = Depends(auth.get_current_user)):
    # Admins can filter by company via the query param as before.
    # Managers are always scoped to exactly their granted departments
    # (dept_scope), ignoring `company` -- there's no company switcher in
    # their UI. HODs are scoped to their granted companies (company_scope,
    # every department within them); if they also pass `company`, it must
    # be one of their own and narrows the view to just that company.
    #
    # `period` (a 'YYYY-MM' 19th-18th company period) is an alternative to
    # `days` -- resolve_window() turns whichever was given into the same
    # {start, end} shape every query downstream filters on.
    window = _window(days, period)
    scope = auth.dept_scope_for(user)
    cscope = auth.company_scope_for(user)
    if cscope is not None and company:
        if company not in cscope:
            raise HTTPException(403, "You don't have access to that company.")
        cscope = [company]
    plain_company_filter = company if (scope is None and cscope is None) else None
    emps = ac.score_anomalies(
        ac.employee_rows(window["start"], window["end"], company=plain_company_filter,
                          dept_scope=scope, company_scope=cscope)
    )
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
        "punctual": sum(1 for e in emps if e["punctual"]),
        "totalEarly": sum(e["early"] for e in emps),
        "shortShiftTotal": sum(e["shortShift"] for e in emps),
        "lateWithOtTotal": sum(e["lateWithOt"] for e in emps),
    }
    # "Needs attention" shows every flagged employee, not a top-N slice --
    # this is the list HR actually needs to act on, so truncating it would
    # hide people who need follow-up. emps is already sorted by anomaly
    # score (descending) from score_anomalies, so the worst cases lead.
    flagged_employees = [e for e in emps if e["flagged"]]

    # Every punctual employee, not a top-10 slice -- same reasoning as
    # flagged_employees above: the frontend table scrolls, so there's no
    # need to truncate here and silently hide most of the 61-vs-10
    # mismatch that used to show up between kpis.punctual and this list.
    return {"kpis": kpis, "departments": dept_summary, "flaggedEmployees": flagged_employees,
            "topPunctual": sorted((e for e in emps if e["punctual"]), key=lambda e: -e["scheduled"]),
            "windowDays": window["days"], "period": window["period"], "windowLabel": window["label"],
            "company": company}


@app.get("/api/companies")
def list_companies(user: dict = Depends(auth.get_current_user)):
    if user["role"] == "manager":
        # No separate query needed -- a manager's own department grants
        # already say exactly which companies they can see.
        companies = sorted({d["company"] for d in user["departments"] if d["company"]})
        return [{"company": c} for c in companies]
    if user["role"] == "hod":
        if not user["companies"]:
            return []
        with get_conn() as conn:
            placeholders = ",".join(["%s"] * len(user["companies"]))
            rows = conn.execute(
                f"SELECT company, COUNT(*) as employees FROM employees "
                f"WHERE company IN ({placeholders}) GROUP BY company ORDER BY company",
                user["companies"],
            ).fetchall()
        return [dict(r) for r in rows]
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT company, COUNT(*) as employees FROM employees "
            "WHERE company IS NOT NULL AND company != '' "
            "GROUP BY company ORDER BY company"
        ).fetchall()
    return [dict(r) for r in rows]


@app.get("/api/departments")
def list_departments(company: str | None = None, user: dict = Depends(auth.get_current_user)):
    if user["role"] == "manager":
        depts = user["departments"]
        if company:
            depts = [d for d in depts if d["company"] == company]
        # employees counts aren't loaded here (would need a per-dept
        # query) -- the sidebar and dept picker only ever read `.dept`
        # and `.employees`, and 0 renders fine; the department detail
        # page fetches the real count once you open it.
        return [{"dept": d["dept"], "company": d["company"], "employees": 0} for d in depts]

    if user["role"] == "hod":
        allowed = user["companies"]
        if company:
            if company not in allowed:
                raise HTTPException(403, "You don't have access to that company.")
            allowed = [company]
        if not allowed:
            return []
        # Grouped by (company, dept) together, not just dept -- an HOD
        # granted more than one company could otherwise have same-named
        # departments in different companies silently merged into one
        # row with a combined count.
        with get_conn() as conn:
            placeholders = ",".join(["%s"] * len(allowed))
            rows = conn.execute(
                f"SELECT company, dept, COUNT(*) as employees FROM employees "
                f"WHERE company IN ({placeholders}) GROUP BY company, dept ORDER BY company, dept",
                allowed,
            ).fetchall()
        return [{"company": r["company"], "dept": r["dept"], "employees": r["employees"]} for r in rows]

    with get_conn() as conn:
        if company:
            rows = conn.execute(
                "SELECT dept, COUNT(*) as employees FROM employees "
                "WHERE company = %s GROUP BY dept ORDER BY dept",
                (company,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT dept, COUNT(*) as employees FROM employees GROUP BY dept ORDER BY dept"
            ).fetchall()
    return [dict(r) for r in rows]


@app.get("/api/departments/all")
def list_all_departments(admin: dict = Depends(auth.require_admin)):
    """Every distinct (company, dept) pair with a headcount -- used by the
    admin panel's department-grant picker when creating/editing a manager.
    Unlike GET /api/departments, this always groups by company AND dept
    together so same-named departments in different companies show up as
    distinct, selectable rows.

    Registered here, ahead of GET /api/departments/{dept}, on purpose:
    FastAPI matches routes in registration order, and {dept} is a path
    parameter that would otherwise greedily match the literal segment
    "all" first, shadowing this route entirely and turning every request
    here into a 404 department lookup for a department named "all"."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT company, dept, COUNT(*) as employees FROM employees "
            "GROUP BY company, dept ORDER BY company, dept"
        ).fetchall()
    return [{"company": r["company"] or "", "dept": r["dept"], "employees": r["employees"]} for r in rows]


# The department is a {dept:path} so a name containing a slash (R&D/QA) can be opened. The /report route must be
# registered first: otherwise "Finance/report" would be read as a department called "Finance/report".
@app.get("/api/departments/{dept:path}/report")
def department_report(dept: str, days: int = 30, period: str | None = None, company: str | None = None,
                       user: dict = Depends(auth.get_current_user)):
    company = auth.effective_company(user, company)
    auth.assert_department_access(user, dept, company)
    window = _window(days, period)
    emps = ac.score_anomalies(ac.employee_rows(window["start"], window["end"], dept, company))
    if not emps:
        raise HTTPException(404, f"No data for department '{dept}' in this window")
    pdf_bytes = reports.generate_department_report(dept, window, emps, company=company)
    safe_name = re.sub(r"[^A-Za-z0-9]", "_", f"{company}_{dept}" if company else dept)
    return Response(
        content=pdf_bytes, media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}_attendance_report.pdf"'},
    )


@app.get("/api/departments/{dept:path}")
def department_detail(dept: str, days: int = 30, period: str | None = None, company: str | None = None,
                       user: dict = Depends(auth.get_current_user)):
    # company is optional so old links without it still work for admins,
    # but when a company IS selected (dept names aren't guaranteed unique
    # across companies) this keeps the drill-down scoped to that company
    # instead of silently pooling in a same-named department from another
    # company. Managers must always match one of their explicit grants.
    company = auth.effective_company(user, company)
    auth.assert_department_access(user, dept, company)
    window = _window(days, period)
    emps = ac.score_anomalies(ac.employee_rows(window["start"], window["end"], dept, company))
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
        "punctual": sum(1 for e in emps if e["punctual"]),
        "shortShiftTotal": sum(e["shortShift"] for e in emps),
        "lateWithOtTotal": sum(e["lateWithOt"] for e in emps),
    }
    return {"dept": dept, "company": company, "kpis": kpis, "employees": emps,
            "windowDays": window["days"], "period": window["period"], "windowLabel": window["label"]}


@app.get("/api/employees/search")
def search_employees(q: str = "", user: dict = Depends(auth.get_current_user)):
    """Looks up employees by name or employee number, across every
    department the caller can see -- not just whatever department/company
    is currently selected in the navbar. Powers the navbar search field.

    Scoped the same way as everywhere else: admins search everyone,
    managers only within their exact (company, dept) grants, HODs only
    within their granted companies. Registered ahead of
    GET /api/employees/{emp_no} on purpose -- see /api/departments/all
    above for why route registration order matters here.
    """
    q = q.strip()
    if len(q) < 2:
        # Too short to be a useful match and would otherwise return a huge
        # unscoped-feeling list on every keystroke -- require at least 2
        # characters before hitting the database.
        return []

    like = f"%{q}%"
    where = "(name ILIKE %s OR emp_no ILIKE %s)"
    params = [like, like]

    scope = auth.dept_scope_for(user)
    cscope = auth.company_scope_for(user)
    if scope is not None:
        if not scope:
            return []
        clause = " OR ".join(["(COALESCE(company, '') = %s AND dept = %s)"] * len(scope))
        where += f" AND ({clause})"
        for c, d in scope:
            params.extend([c or "", d])
    elif cscope is not None:
        if not cscope:
            return []
        placeholders = ", ".join(["%s"] * len(cscope))
        where += f" AND company IN ({placeholders})"
        params.extend(cscope)

    with get_conn() as conn:
        rows = conn.execute(
            f"SELECT emp_no, name, dept, company FROM employees WHERE {where} "
            f"ORDER BY name LIMIT 15",
            params,
        ).fetchall()
    return [{"empNo": r["emp_no"], "name": r["name"], "dept": r["dept"], "company": r["company"]} for r in rows]


@app.get("/api/employees/{emp_no}")
def employee_detail(emp_no: str, days: int = 365, period: str | None = None,
                     user: dict = Depends(auth.get_current_user)):
    window = _window(days, period)
    with get_conn() as conn:
        emp = conn.execute("SELECT * FROM employees WHERE emp_no = %s", (emp_no,)).fetchone()
        if not emp:
            raise HTTPException(404, "Employee not found")
        # Access is checked against the employee's OWN dept/company, not
        # anything the caller passed in -- a manager can't view someone
        # outside their granted departments no matter what URL they hit.
        auth.assert_department_access(user, emp["dept"], emp["company"] or "")
        daily = conn.execute(
            "SELECT date, day_name, shift, time_in, time_out, late_min, early_min, ot_min, code, remarks "
            "FROM attendance WHERE emp_no = %s AND date >= %s AND date <= %s ORDER BY date",
            (emp_no, window["start"], window["end"]),
        ).fetchall()

    stats_row = _peer_stats(emp, window)
    my_stats = next((e for e in stats_row if e["empNo"] == emp_no), None)
    # Fixed 19th-anchored weekly chunks when the window came from a company
    # period, real ISO weeks otherwise -- see employee_weekly_hours.
    weekly_hours = ac.employee_weekly_hours(
        emp_no, window["start"], window["end"],
        period_anchor=window["start"] if window["period"] else None,
    )

    return {
        "empNo": emp_no, "name": emp["name"], "dept": emp["dept"], "grade": emp["grade"],
        "status": emp["status"],
        "stats": my_stats,
        "days": [dict(d) for d in daily],
        "weeklyHours": weekly_hours,
        "windowDays": window["days"], "period": window["period"], "windowLabel": window["label"],
    }


@app.get("/api/employees/{emp_no}/report")
def employee_report(emp_no: str, days: int = 365, period: str | None = None,
                     user: dict = Depends(auth.get_current_user)):
    window = _window(days, period)
    with get_conn() as conn:
        emp = conn.execute("SELECT * FROM employees WHERE emp_no = %s", (emp_no,)).fetchone()
        if not emp:
            raise HTTPException(404, "Employee not found")
        auth.assert_department_access(user, emp["dept"], emp["company"] or "")
        daily = conn.execute(
            "SELECT date, day_name, shift, time_in, time_out, late_min, early_min, ot_min, code, remarks "
            "FROM attendance WHERE emp_no = %s AND date >= %s AND date <= %s ORDER BY date",
            (emp_no, window["start"], window["end"]),
        ).fetchall()

    stats_row = _peer_stats(emp, window)
    my_stats = next((e for e in stats_row if e["empNo"] == emp_no), None)
    if not my_stats:
        raise HTTPException(404, "No attendance data for this employee in this window")
    weekly_hours = ac.employee_weekly_hours(
        emp_no, window["start"], window["end"],
        period_anchor=window["start"] if window["period"] else None,
    )

    pdf_bytes = reports.generate_employee_report(dict(emp), my_stats, [dict(d) for d in daily], window, weekly_hours)
    safe_name = re.sub(r"[^A-Za-z0-9]", "_", emp["name"])
    return Response(
        content=pdf_bytes, media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}_attendance_report.pdf"'},
    )


@app.get("/api/analytics")
def analytics(days: int = 90, period: str | None = None, dept: str | None = None,
              company: str | None = None, user: dict = Depends(auth.get_current_user)):
    window = _window(days, period)

    # Managers are always scoped to their granted departments (dept_scope).
    # If they pass a specific dept (drilling into one from their own
    # list), it's validated against their grants and narrows to just that
    # one; otherwise the view aggregates across everything they're
    # granted. HODs are scoped to their granted companies (company_scope,
    # every department within them); passing `company` narrows to one of
    # their own companies. Admins keep the original dept/company
    # query-param behavior unchanged (both scopes stay None).
    scope = auth.dept_scope_for(user)
    cscope = auth.company_scope_for(user)

    if scope is not None and dept:
        auth.assert_department_access(user, dept, company)
        scope = [(company or "", dept)]

    if cscope is not None and company:
        if company not in cscope:
            raise HTTPException(403, "You don't have access to that company.")
        cscope = [company]

    # scope_params holds only the dept/company scoping params -- the date
    # range is no longer folded in here, since (unlike the old single
    # `cutoff`) the weekly query below needs a different, longer params
    # tuple than the others when it's grouping by fixed period-anchored
    # chunks instead of ISO weeks.
    scope_params = []
    if scope is not None:
        if not scope:
            filter_clause = "AND 1=0"
        else:
            clause = " OR ".join(["(COALESCE(e.company, '') = %s AND e.dept = %s)"] * len(scope))
            filter_clause = f"AND ({clause})"
            for c, d in scope:
                scope_params.extend([c or "", d])
    elif cscope is not None:
        if not cscope:
            # Authenticated hod with no company grants yet -- show
            # nothing rather than erroring or falling back to "all".
            filter_clause = "AND 1=0"
        else:
            placeholders = ", ".join(["%s"] * len(cscope))
            filter_clause = f"AND e.company IN ({placeholders})"
            scope_params.extend(cscope)
    else:
        # Built up rather than a single fixed clause, since dept and company
        # filters are independent -- either, both, or neither may be present.
        filters = []
        if dept:
            filters.append("AND e.dept = %s")
            scope_params.append(dept)
        if company:
            filters.append("AND e.company = %s")
            scope_params.append(company)
        filter_clause = " ".join(filters)
    scope_params = tuple(scope_params)
    range_params = (window["start"], window["end"]) + scope_params

    with get_conn() as conn:
        # Weekly trend: grouped by fixed 7-day chunks counted from the
        # period's own start (the 19th) when a company period is active,
        # matching how "week 1 / week 2 / ..." is understood for payroll
        # purposes -- otherwise (a rolling day-count window) grouped by
        # real ISO calendar weeks, unchanged from before.
        if window["period"]:
            weekly_params = (window["start"],) + range_params
            weekly = conn.execute(f"""
                SELECT ((a.date::date - %s::date) / 7) AS wk, MIN(a.date) AS week_start,
                    SUM(CASE WHEN a.code NOT IN ('R','H') THEN 1 ELSE 0 END) AS scheduled,
                    SUM(CASE WHEN a.code='L' THEN 1 ELSE 0 END) AS late,
                    SUM(CASE WHEN a.early_min > 0 THEN 1 ELSE 0 END) AS early,
                    SUM(CASE WHEN a.code='M' THEN 1 ELSE 0 END) AS missing,
                    SUM(a.ot_min) AS ot_min_total
                FROM attendance a JOIN employees e ON e.emp_no = a.emp_no
                WHERE a.date >= %s AND a.date <= %s {filter_clause}
                GROUP BY wk ORDER BY wk
            """, weekly_params).fetchall()
        else:
            weekly = conn.execute(f"""
                SELECT to_char(a.date::date, 'IYYY-IW') AS wk, MIN(a.date) AS week_start,
                    SUM(CASE WHEN a.code NOT IN ('R','H') THEN 1 ELSE 0 END) AS scheduled,
                    SUM(CASE WHEN a.code='L' THEN 1 ELSE 0 END) AS late,
                    -- early_min > 0, not code='E' -- see analytics_core.py's
                    -- EMP_AGG_SQL comment for why code='E' undercounts.
                    SUM(CASE WHEN a.early_min > 0 THEN 1 ELSE 0 END) AS early,
                    SUM(CASE WHEN a.code='M' THEN 1 ELSE 0 END) AS missing,
                    SUM(a.ot_min) AS ot_min_total
                FROM attendance a JOIN employees e ON e.emp_no = a.emp_no
                WHERE a.date >= %s AND a.date <= %s {filter_clause}
                GROUP BY wk ORDER BY wk
            """, range_params).fetchall()

        dow = conn.execute(f"""
            SELECT a.day_name AS day,
                SUM(CASE WHEN a.code NOT IN ('R','H') THEN 1 ELSE 0 END) AS scheduled,
                SUM(CASE WHEN a.code='L' THEN 1 ELSE 0 END) AS late,
                SUM(CASE WHEN a.early_min > 0 THEN 1 ELSE 0 END) AS early
            FROM attendance a JOIN employees e ON e.emp_no = a.emp_no
            WHERE a.date >= %s AND a.date <= %s {filter_clause} AND a.day_name IS NOT NULL
            GROUP BY a.day_name
        """, range_params).fetchall()

        late_dist = conn.execute(f"""
            SELECT a.late_min FROM attendance a JOIN employees e ON e.emp_no = a.emp_no
            WHERE a.date >= %s AND a.date <= %s {filter_clause} AND a.code = 'L'
        """, range_params).fetchall()

        daily = conn.execute(f"""
            SELECT a.date,
                SUM(CASE WHEN a.code NOT IN ('R','H') THEN 1 ELSE 0 END) AS scheduled,
                SUM(CASE WHEN a.code='L' THEN 1 ELSE 0 END) AS late
            FROM attendance a JOIN employees e ON e.emp_no = a.emp_no
            WHERE a.date >= %s AND a.date <= %s {filter_clause}
            GROUP BY a.date ORDER BY a.date
        """, range_params).fetchall()

    weekly_trend = []
    for r in weekly:
        sched = r["scheduled"] or 1
        weekly_trend.append({
            "week": r["week_start"],
            "latePct": round(100 * (r["late"] or 0) / sched, 1),
            "earlyPct": round(100 * (r["early"] or 0) / sched, 1),
            "missing": r["missing"] or 0,
            "otHours": round((r["ot_min_total"] or 0) / 60, 1),
        })

    dow_map = {r["day"]: r for r in dow}
    day_of_week = []
    for day in ac.WEEKDAY_ORDER:
        r = dow_map.get(day)
        sched_raw = (r["scheduled"] if r else 0) or 0
        sched = sched_raw or 1
        day_of_week.append({
            "day": day, "shortDay": day[:3],
            "latePct": round(100 * ((r["late"] if r else 0) or 0) / sched, 1) if r else 0,
            "earlyPct": round(100 * ((r["early"] if r else 0) or 0) / sched, 1) if r else 0,
            # Weekend bars are typically based on a tiny fraction of staff
            # (a dedicated on-call/rotational group), not the whole
            # company -- surfacing the real sample size keeps that from
            # reading as "the whole company's weekend late rate."
            "scheduled": sched_raw,
        })

    buckets = [(0, 15), (15, 30), (30, 60), (60, 120), (120, 10_000)]
    bucket_labels = ["0-15m", "15-30m", "30-60m", "1-2h", "2h+"]
    counts = [0] * len(buckets)
    for r in late_dist:
        v = r["late_min"] or 0
        for i, (lo, hi) in enumerate(buckets):
            if lo <= v < hi:
                counts[i] += 1
                break
    late_distribution = [{"bucket": bucket_labels[i], "count": counts[i]} for i in range(len(buckets))]

    daily_heatmap = []
    for r in daily:
        sched = r["scheduled"] or 0
        daily_heatmap.append({
            "date": r["date"],
            "latePct": round(100 * (r["late"] or 0) / sched, 1) if sched else 0,
            "scheduled": sched,
        })

    all_emps = ac.employee_rows(window["start"], window["end"], dept, company, dept_scope=scope, company_scope=cscope)
    dept_group = {}
    for e in all_emps:
        d = dept_group.setdefault(e["dept"], {"dept": e["dept"], "employees": 0, "late": 0, "early": 0,
                                                "missing": 0, "scheduled": 0, "otDays": 0})
        d["employees"] += 1
        d["late"] += e["late"]
        d["early"] += e["early"]
        d["missing"] += e["missing"]
        d["scheduled"] += e["scheduled"]
        d["otDays"] += e["otDays"]
    dept_comparison = []
    for d in sorted(dept_group.values(), key=lambda x: -x["employees"])[:6]:
        sched = d["scheduled"] or 1
        dept_comparison.append({
            "dept": d["dept"],
            "Late %": round(100 * d["late"] / sched, 1),
            "Early leave %": round(100 * d["early"] / sched, 1),
            "Late hours %": round(100 * d["otDays"] / sched, 1),
            "Anomaly %": round(100 * d["missing"] / sched, 1),
        })

    eligible = [e for e in all_emps if e["scheduled"] >= 10]
    most_punctual = sorted(eligible, key=lambda e: (e["latePct"], e["missing"]))[:5]
    needs_attention = sorted(eligible, key=lambda e: (-e["latePct"], -e["missing"]))[:5]

    return {
        "windowDays": window["days"],
        "period": window["period"],
        "windowLabel": window["label"],
        "company": company,
        "weeklyTrend": weekly_trend,
        "dayOfWeek": day_of_week,
        "lateDistribution": late_distribution,
        "dailyHeatmap": daily_heatmap,
        "deptComparison": dept_comparison,
        "mostPunctual": most_punctual,
        "needsAttention": needs_attention,
    }


# =========================================================================
# User management -- all admin-only. Lets HR create manager accounts and
# grant/revoke which (company, dept) pairs each one can see, without
# touching the database directly after the first admin is bootstrapped
# (see bootstrap_admin.py).
# =========================================================================

class DepartmentGrant(BaseModel):
    company: str
    dept: str


class CreateUserRequest(BaseModel):
    username: str
    name: str
    password: str
    role: str  # "admin", "hod", or "manager"
    departments: list[DepartmentGrant] = []  # used when role == "manager"
    companies: list[str] = []                # used when role == "hod"


class UpdateUserRequest(BaseModel):
    name: str | None = None
    role: str | None = None
    active: bool | None = None
    departments: list[DepartmentGrant] | None = None  # None = leave as-is, [] = revoke everything
    companies: list[str] | None = None                 # same, for hod company grants


class ResetPasswordRequest(BaseModel):
    password: str


def _check_password(password: str):
    if len(password) < 8:
        raise HTTPException(400, "Password must be at least 8 characters")
    if len(password.encode()) > auth.MAX_PASSWORD_BYTES:
        raise HTTPException(400, f"Password must be at most {auth.MAX_PASSWORD_BYTES} bytes")


def _set_user_departments(conn, user_id: int, departments: list[DepartmentGrant]):
    conn.execute("DELETE FROM user_department_access WHERE user_id = %s", (user_id,))
    if departments:
        conn.executemany(
            "INSERT INTO user_department_access (user_id, company, dept) VALUES (%s,%s,%s) "
            "ON CONFLICT DO NOTHING",
            [(user_id, d.company or "", d.dept) for d in departments],
        )


def _set_user_companies(conn, user_id: int, companies: list[str]):
    conn.execute("DELETE FROM user_company_access WHERE user_id = %s", (user_id,))
    if companies:
        conn.executemany(
            "INSERT INTO user_company_access (user_id, company) VALUES (%s,%s) ON CONFLICT DO NOTHING",
            [(user_id, c) for c in companies],
        )


def _user_out(conn, row) -> dict:
    departments = conn.execute(
        "SELECT company, dept FROM user_department_access WHERE user_id = %s ORDER BY company, dept",
        (row["id"],),
    ).fetchall()
    companies = conn.execute(
        "SELECT company FROM user_company_access WHERE user_id = %s ORDER BY company", (row["id"],)
    ).fetchall()
    return {
        "id": row["id"], "username": row["username"], "name": row["name"],
        "role": row["role"], "active": row["active"], "createdAt": row["created_at"],
        "departments": [{"company": d["company"], "dept": d["dept"]} for d in departments],
        "companies": [c["company"] for c in companies],
    }


@app.get("/api/users")
def list_users(admin: dict = Depends(auth.require_admin)):
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM users ORDER BY username").fetchall()
        return [_user_out(conn, r) for r in rows]


@app.post("/api/users")
def create_user(body: CreateUserRequest, admin: dict = Depends(auth.require_admin)):
    if body.role not in ("admin", "hod", "manager"):
        raise HTTPException(400, "role must be 'admin', 'hod', or 'manager'")
    _check_password(body.password)
    body.username = body.username.strip()
    body.name = body.name.strip()
    if not body.username or not body.name:
        raise HTTPException(400, "Username and display name can't be blank")
    with get_conn() as conn:
        existing = conn.execute("SELECT id FROM users WHERE username = %s", (body.username,)).fetchone()
        if existing:
            raise HTTPException(409, "That username is already taken")
        cur = conn.execute(
            "INSERT INTO users (username, name, password_hash, role, active, created_at) "
            "VALUES (%s,%s,%s,%s,TRUE,%s) RETURNING id",
            (body.username, body.name, auth.hash_password(body.password), body.role,
             datetime.datetime.now().isoformat(timespec="seconds")),
        )
        new_id = cur.fetchone()["id"]
        cur.close()
        if body.role == "manager":
            _set_user_departments(conn, new_id, body.departments)
        elif body.role == "hod":
            _set_user_companies(conn, new_id, body.companies)
        row = conn.execute("SELECT * FROM users WHERE id = %s", (new_id,)).fetchone()
        result = _user_out(conn, row)
    logger.info("Admin %s created user %r (role=%s)", admin["username"], body.username, body.role)
    return result


@app.patch("/api/users/{user_id}")
def update_user(user_id: int, body: UpdateUserRequest, admin: dict = Depends(auth.require_admin)):
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = %s", (user_id,)).fetchone()
        if not row:
            raise HTTPException(404, "User not found")

        if body.role is not None and body.role not in ("admin", "hod", "manager"):
            raise HTTPException(400, "role must be 'admin', 'hod', or 'manager'")
        if body.active is False and row["id"] == admin["id"]:
            raise HTTPException(400, "You can't deactivate your own account")
        if body.role is not None and body.role != "admin" and row["id"] == admin["id"] and row["role"] == "admin":
            raise HTTPException(400, "You can't demote your own account -- have another admin do it")

        updates, params = [], []
        if body.name is not None:
            if not body.name.strip():
                raise HTTPException(400, "Display name can't be blank")
            updates.append("name = %s")
            params.append(body.name.strip())
        if body.role is not None:
            updates.append("role = %s")
            params.append(body.role)
        if body.active is not None:
            updates.append("active = %s")
            params.append(body.active)
        if updates:
            params.append(user_id)
            conn.execute(f"UPDATE users SET {', '.join(updates)} WHERE id = %s", params)

        # Grants are cleared for whichever role no longer applies (so an
        # old manager's department grants don't linger unused after
        # they're promoted to hod, for example) and only rewritten when
        # the caller actually provided a new list for the role that's in
        # effect after this update.
        effective_role = body.role if body.role is not None else row["role"]
        if effective_role != "manager":
            _set_user_departments(conn, user_id, [])
        elif body.departments is not None:
            _set_user_departments(conn, user_id, body.departments)
        if effective_role != "hod":
            _set_user_companies(conn, user_id, [])
        elif body.companies is not None:
            _set_user_companies(conn, user_id, body.companies)

        row = conn.execute("SELECT * FROM users WHERE id = %s", (user_id,)).fetchone()
        result = _user_out(conn, row)
    logger.info("Admin %s updated user id=%s", admin["username"], user_id)
    return result


@app.post("/api/users/{user_id}/reset-password")
def reset_password(user_id: int, body: ResetPasswordRequest, admin: dict = Depends(auth.require_admin)):
    _check_password(body.password)
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE users SET password_hash = %s WHERE id = %s", (auth.hash_password(body.password), user_id)
        )
        if cur.rowcount == 0:
            raise HTTPException(404, "User not found")
        cur.close()
    logger.info("Admin %s reset password for user id=%s", admin["username"], user_id)
    return {"ok": True}


@app.delete("/api/users/{user_id}")
def delete_user(user_id: int, admin: dict = Depends(auth.require_admin)):
    if user_id == admin["id"]:
        raise HTTPException(400, "You can't delete your own account")
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM users WHERE id = %s", (user_id,))
        deleted = cur.rowcount
        cur.close()
    if deleted == 0:
        raise HTTPException(404, "User not found")
    logger.info("Admin %s deleted user id=%s", admin["username"], user_id)
    return {"deleted": user_id}

