"""Request bodies. (Responses are plain dicts shaped by the services, matching what the frontend reads.)"""

from pydantic import BaseModel

from app.domain.access import DepartmentGrant


class LoginRequest(BaseModel):
    username: str
    password: str


class DepartmentGrantBody(BaseModel):
    company: str
    dept: str

    def to_domain(self) -> DepartmentGrant:
        return DepartmentGrant(self.company or "", self.dept)


class CreateUserRequest(BaseModel):
    username: str
    name: str
    password: str
    role: str  # "admin", "hod" or "manager"; checked by the service so the error is a readable 400
    departments: list[DepartmentGrantBody] = []  # used when role == "manager"
    companies: list[str] = []  # used when role == "hod"


class UpdateUserRequest(BaseModel):
    name: str | None = None
    role: str | None = None
    active: bool | None = None
    departments: list[DepartmentGrantBody] | None = None  # None = leave as is, [] = revoke everything
    companies: list[str] | None = None  # same, for an HOD's company grants


class ResetPasswordRequest(BaseModel):
    password: str
