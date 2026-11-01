"""Which companies, departments and employees a user can browse and search."""

from app.domain.access import CurrentUser
from app.domain.roles import Role
from app.exceptions import PermissionDeniedError
from app.repositories.filters import EmployeeScope
from app.repositories.unit_of_work import UnitOfWorkFactory

MIN_SEARCH_LENGTH = 2


class DirectoryService:
    def __init__(self, uow_factory: UnitOfWorkFactory) -> None:
        self._uow_factory = uow_factory

    def companies(self, user: CurrentUser) -> list[dict]:
        if user.role is Role.MANAGER:
            # A manager's own department grants already say which companies they can see.
            return [{"company": c} for c in sorted({d.company for d in user.departments if d.company})]
        with self._uow_factory() as uow:
            if user.role is Role.HOD:
                return [dict(r) for r in uow.employees.company_headcounts(user.companies)]
            return [dict(r) for r in uow.employees.company_headcounts()]

    def departments(self, user: CurrentUser, company: str | None = None) -> list[dict]:
        if user.role is Role.MANAGER:
            granted = [d for d in user.departments if not company or d.company == company]
            # Headcounts are not loaded here (that would be a query per department); the sidebar
            # only reads `dept`, and the department page fetches the real count once opened.
            return [{"dept": d.dept, "company": d.company, "employees": 0} for d in granted]

        with self._uow_factory() as uow:
            if user.role is Role.HOD:
                allowed = list(user.companies)
                if company:
                    if company not in allowed:
                        raise PermissionDeniedError("You don't have access to that company.")
                    allowed = [company]
                # Grouped by (company, dept) together: an HOD with several companies must not
                # see same-named departments of different companies merged into one row.
                rows = uow.employees.company_department_headcounts(allowed)
                return [{"company": r["company"], "dept": r["dept"], "employees": r["employees"]} for r in rows]
            return [dict(r) for r in uow.employees.department_headcounts(company)]

    def all_departments(self) -> list[dict]:
        """Every distinct (company, dept) pair with a headcount, for the admin's grant picker."""
        with self._uow_factory() as uow:
            rows = uow.employees.company_department_headcounts()
        return [{"company": r["company"] or "", "dept": r["dept"], "employees": r["employees"]} for r in rows]

    def search_employees(self, user: CurrentUser, text: str) -> list[dict]:
        """Employees by name or number, across everything the user can see (not just the department
        currently open): admins search everyone, managers their exact grants, HODs their companies."""
        text = text.strip()
        if len(text) < MIN_SEARCH_LENGTH:
            # Too short to be a useful match; would return a huge list on every keystroke.
            return []
        scope = EmployeeScope.of(dept_scope=user.dept_scope(), company_scope=user.company_scope())
        with self._uow_factory() as uow:
            rows = uow.employees.search(text, scope)
        return [{"empNo": r["emp_no"], "name": r["name"], "dept": r["dept"], "company": r["company"]} for r in rows]
