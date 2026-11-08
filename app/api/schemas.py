"""Request bodies. (Responses are plain dicts shaped by the services, matching what the frontend reads.)"""

from pydantic import BaseModel, field_validator

from app.domain.access import DepartmentGrant


def _has_nul(value) -> bool:
    if isinstance(value, str):
        return "\x00" in value
    if isinstance(value, (list, tuple)):
        return any(_has_nul(v) for v in value)
    return False


class RequestBody(BaseModel):
    """Base for every request body. PostgreSQL cannot store a NUL character, so refuse it here with a 422
    instead of letting the database driver fail with a 500."""

    @field_validator("*", mode="after")
    @classmethod
    def _no_nul_characters(cls, value):
        if _has_nul(value):
            raise ValueError("must not contain a NUL character")
        return value


class LoginRequest(RequestBody):
    username: str
    password: str


class DepartmentGrantBody(RequestBody):
    company: str
    dept: str

    def to_domain(self) -> DepartmentGrant:
        return DepartmentGrant(self.company or "", self.dept)


class CreateUserRequest(RequestBody):
    username: str
    name: str
    password: str
    role: str  # "admin", "hod" or "manager"; checked by the service so the error is a readable 400
    departments: list[DepartmentGrantBody] = []  # used when role == "manager"
    companies: list[str] = []  # used when role == "hod"


class UpdateUserRequest(RequestBody):
    name: str | None = None
    role: str | None = None
    active: bool | None = None
    departments: list[DepartmentGrantBody] | None = None  # None = leave as is, [] = revoke everything
    companies: list[str] | None = None  # same, for an HOD's company grants


class ResetPasswordRequest(RequestBody):
    password: str


class ChangePasswordRequest(RequestBody):
    current_password: str
    new_password: str
