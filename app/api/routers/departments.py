from fastapi import APIRouter, Response

from app.api.dependencies import Admin, Analytics, AnyUser, Directory, Reports

router = APIRouter(prefix="/api/departments", tags=["departments"])

# ROUTE ORDER MATTERS. FastAPI matches in registration order, and "{dept:path}" matches any text.
# "/all" must come before it or it would be read as a department named "all". "/{dept}/report" must
# come before "/{dept}" or "Finance/report" would be read as a department called "Finance/report".
# The path converter lets a department name containing a slash (R&D/QA) be opened.


@router.get("")
def list_departments(user: AnyUser, directory: Directory, company: str | None = None) -> list[dict]:
    return directory.departments(user, company)


@router.get("/all")
def list_all_departments(admin: Admin, directory: Directory) -> list[dict]:
    """Every distinct (company, dept) pair with a headcount, for the admin panel's grant picker.
    Always grouped by company AND department so same-named departments in different companies stay
    distinct, selectable rows."""
    return directory.all_departments()


@router.get("/{dept:path}/report")
def department_report(
    dept: str,
    user: AnyUser,
    analytics: Analytics,
    reports: Reports,
    days: int = 30,
    period: str | None = None,
    company: str | None = None,
) -> Response:
    company, window, employees = analytics.department_employees(user, dept, days, period, company)
    pdf = reports.department_report(dept, window, employees, company)
    return Response(
        content=pdf.content, media_type=pdf.media_type, headers={"Content-Disposition": pdf.content_disposition}
    )


@router.get("/{dept:path}")
def department_detail(
    dept: str,
    user: AnyUser,
    analytics: Analytics,
    days: int = 30,
    period: str | None = None,
    company: str | None = None,
) -> dict:
    # `company` is optional so old links without it still work for admins. When one IS given it keeps
    # the drill-down to that company instead of pooling a same-named department from another.
    # Managers must always match one of their explicit grants.
    return analytics.department_detail(user, dept, days, period, company)
