"""
Who is asking, and what they may see.

``CurrentUser`` owns the access rules (previously a set of free functions taking a
dict), so a route only has to ask the user, never re-derive the role logic.
"""

from dataclasses import dataclass

from app.domain.roles import Role
from app.exceptions import BadRequestError, PermissionDeniedError


@dataclass(frozen=True)
class DepartmentGrant:
    company: str
    dept: str


@dataclass(frozen=True)
class CurrentUser:
    """
    The authenticated account with its grants, loaded fresh from the database on every
    request (never from the token), so deactivating someone or changing their access
    takes effect immediately.

    ``companies`` only matters for an HOD and ``departments`` only for a manager.
    An admin is not scoped by either.
    """

    id: int
    username: str
    name: str
    role: Role
    companies: tuple[str, ...] = ()
    departments: tuple[DepartmentGrant, ...] = ()

    @property
    def is_admin(self) -> bool:
        return self.role is Role.ADMIN

    def dept_scope(self) -> list[tuple[str, str]] | None:
        """The (company, dept) pairs a manager is limited to; None for every other role.
        An empty list (a manager with no grants) means "nothing", never "everything"."""
        if self.role is not Role.MANAGER:
            return None
        return [(d.company, d.dept) for d in self.departments]

    def company_scope(self) -> list[str] | None:
        """The companies an HOD is limited to; None for every other role."""
        if self.role is not Role.HOD:
            return None
        return list(self.companies)

    def effective_company(self, company: str | None) -> str | None:
        """The company a department drill-down should really be narrowed to: an HOD who
        holds exactly one company and did not name one means that company."""
        if company is None and self.role is Role.HOD and len(self.companies) == 1:
            return self.companies[0]
        return company

    def narrow_company_scope(self, company: str | None) -> list[str] | None:
        """
        An HOD's company scope, narrowed to ``company`` when one is requested.
        Asking for a company they do not hold is refused.
        """
        scope = self.company_scope()
        if scope is not None and company:
            if company not in scope:
                raise PermissionDeniedError("You don't have access to that company.")
            return [company]
        return scope

    def assert_department_access(self, dept: str, company: str | None) -> None:
        """
        Raise unless this user may view ``(company, dept)``. Call it on every single
        department/employee drill-down before doing any work.

        Admins always pass. An HOD passes for any department of a company they hold.
        A manager needs an exact (company, dept) grant.

        ``company=None`` means the caller did not say (an HOD with one company then gets that
        one); ``company=""`` means a real department with no company, which no HOD grant covers.
        """
        if self.is_admin:
            return

        if self.role is Role.HOD:
            if company is None:
                if len(self.companies) == 1:
                    return
                raise BadRequestError("Please specify a company - you have access to more than one.")
            if company in self.companies:
                return
            raise PermissionDeniedError("You don't have access to that company.")

        wanted = company or ""
        for grant in self.departments:
            if grant.dept == dept and (grant.company or "") == wanted:
                return
        raise PermissionDeniedError("You don't have access to this department.")

    def to_dict(self) -> dict:
        """The shape ``GET /api/me`` returns."""
        return {
            "id": self.id,
            "username": self.username,
            "name": self.name,
            "role": self.role.value,
            "companies": list(self.companies),
            "departments": [{"company": d.company, "dept": d.dept} for d in self.departments],
        }
