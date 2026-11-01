from fastapi import APIRouter, Response

from app.api.dependencies import Analytics, AnyUser, Directory, Reports

router = APIRouter(prefix="/api/employees", tags=["employees"])


# Registered before "/{emp_no}" on purpose: that is a path parameter and would otherwise match the
# literal segment "search" first (see departments.py for the same rule).
@router.get("/search")
def search_employees(user: AnyUser, directory: Directory, q: str = "") -> list[dict]:
    """Look up employees by name or number across every department the caller can see (not just
    the one open in the navbar). Admins search everyone, managers their exact grants, HODs their companies."""
    return directory.search_employees(user, q)


@router.get("/{emp_no}")
def employee_detail(
    emp_no: str, user: AnyUser, analytics: Analytics, days: int = 365, period: str | None = None
) -> dict:
    return analytics.employee_detail(user, emp_no, days, period)


@router.get("/{emp_no}/report")
def employee_report(
    emp_no: str, user: AnyUser, analytics: Analytics, reports: Reports, days: int = 365, period: str | None = None
) -> Response:
    employee, stats, daily_rows, window, weekly_hours = analytics.employee_report_data(user, emp_no, days, period)
    pdf = reports.employee_report(employee, stats, daily_rows, window, weekly_hours)
    return Response(
        content=pdf.content, media_type=pdf.media_type, headers={"Content-Disposition": pdf.content_disposition}
    )
