"""Account management (admin only): create, change, grant access, reset password, delete."""

import logging
from collections.abc import Sequence

from app.core.clock import Clock
from app.domain.access import CurrentUser, DepartmentGrant
from app.domain.roles import Role
from app.exceptions import BadRequestError, ConflictError, NotFoundError
from app.repositories.unit_of_work import UnitOfWork, UnitOfWorkFactory
from app.services.audit import AuditService
from app.services.auth import PasswordHasher

logger = logging.getLogger("attendance-api")

MIN_PASSWORD_LENGTH = 8
_ROLE_ERROR = "role must be 'admin', 'hod', or 'manager'"
_LAST_ADMIN_ERROR = "At least one active administrator must remain"


def _parse_role(value: str) -> Role:
    try:
        return Role(value)
    except ValueError:
        raise BadRequestError(_ROLE_ERROR) from None


class UserService:
    def __init__(self, uow_factory: UnitOfWorkFactory, hasher: PasswordHasher, clock: Clock, audit: AuditService) -> None:
        self._audit = audit
        self._uow_factory = uow_factory
        self._hasher = hasher
        self._clock = clock

    # -- validation -------------------------------------------------------------------------

    def _check_password(self, password: str) -> None:
        if len(password) < MIN_PASSWORD_LENGTH:
            raise BadRequestError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters")
        if len(password.encode()) > PasswordHasher.MAX_PASSWORD_BYTES:
            raise BadRequestError(f"Password must be at most {PasswordHasher.MAX_PASSWORD_BYTES} bytes")

    # -- presentation -----------------------------------------------------------------------

    @staticmethod
    def _present(
        row: dict, departments: Sequence[DepartmentGrant], companies: Sequence[str]
    ) -> dict:
        return {
            "id": row["id"],
            "username": row["username"],
            "name": row["name"],
            "role": row["role"],
            "active": row["active"],
            "createdAt": row["created_at"],
            "departments": [{"company": d.company, "dept": d.dept} for d in departments],
            "companies": list(companies),
        }

    def _present_one(self, uow: UnitOfWork, row: dict) -> dict:
        return self._present(row, uow.users.department_grants(row["id"]), uow.users.company_grants(row["id"]))

    @staticmethod
    def _apply_grants(
        uow: UnitOfWork,
        user_id: int,
        role: Role,
        departments: Sequence[DepartmentGrant] | None,
        companies: Sequence[str] | None,
    ) -> None:
        """Write the grants that apply to ``role``; clear the other kind so an old manager's
        department grants do not linger after they become an HOD. ``None`` leaves a list as it is."""
        if role is not Role.MANAGER:
            uow.users.replace_department_grants(user_id, [])
        elif departments is not None:
            uow.users.replace_department_grants(user_id, departments)
        if role is not Role.HOD:
            uow.users.replace_company_grants(user_id, [])
        elif companies is not None:
            uow.users.replace_company_grants(user_id, companies)

    @staticmethod
    def _grant_keys(departments, companies) -> list[str]:
        return [k for k, v in (("departments", departments), ("companies", companies)) if v is not None]

    # -- use cases --------------------------------------------------------------------------

    def list_users(self) -> list[dict]:
        with self._uow_factory() as uow:
            department_grants = uow.users.all_department_grants()
            company_grants = uow.users.all_company_grants()
            return [
                self._present(row, department_grants.get(row["id"], []), company_grants.get(row["id"], []))
                for row in uow.users.list_all()
            ]

    def create(
        self,
        actor: CurrentUser,
        *,
        username: str,
        name: str,
        password: str,
        role: str,
        departments: Sequence[DepartmentGrant] = (),
        companies: Sequence[str] = (),
    ) -> dict:
        role = _parse_role(role)
        self._check_password(password)
        username, name = username.strip(), name.strip()
        if not username or not name:
            raise BadRequestError("Username and display name can't be blank")

        with self._uow_factory() as uow:
            if uow.users.get_by_username(username):
                raise ConflictError("That username is already taken")
            user_id = uow.users.insert(
                username,
                name,
                self._hasher.hash(password),
                role.value,
                self._clock.now().isoformat(timespec="seconds"),
            )
            if role is Role.MANAGER:
                uow.users.replace_department_grants(user_id, departments)
            elif role is Role.HOD:
                uow.users.replace_company_grants(user_id, companies)
            result = self._present_one(uow, uow.users.get(user_id))
            self._audit.record(
                uow, actor, "user.create", "user", user_id, {"username": username, "role": role.value}
            )

        logger.info("Admin %s created user %r (role=%s)", actor.username, username, role.value)
        return result

    def update(
        self,
        actor: CurrentUser,
        user_id: int,
        *,
        name: str | None = None,
        role: str | None = None,
        active: bool | None = None,
        departments: Sequence[DepartmentGrant] | None = None,
        companies: Sequence[str] | None = None,
    ) -> dict:
        """Change an account. ``None`` leaves a field alone; an empty grant list revokes everything."""
        with self._uow_factory() as uow:
            uow.users.lock_role_changes()
            row = uow.users.get(user_id)
            if not row:
                raise NotFoundError("User not found")

            new_role = _parse_role(role) if role is not None else None
            is_self = row["id"] == actor.id
            if active is False and is_self:
                raise BadRequestError("You can't deactivate your own account")
            if new_role is not None and new_role is not Role.ADMIN and is_self and row["role"] == Role.ADMIN:
                raise BadRequestError("You can't demote your own account -- have another admin do it")
            stops_being_admin = (
                row["role"] == Role.ADMIN
                and row["active"]
                and ((new_role is not None and new_role is not Role.ADMIN) or active is False)
            )
            if stops_being_admin and uow.users.count_other_active_admins(user_id) == 0:
                raise BadRequestError(_LAST_ADMIN_ERROR)

            changes: dict[str, object] = {}
            if name is not None:
                if not name.strip():
                    raise BadRequestError("Display name can't be blank")
                changes["name"] = name.strip()
            if new_role is not None:
                changes["role"] = new_role.value
            if active is not None:
                changes["active"] = active
            uow.users.update(user_id, **changes)

            self._apply_grants(uow, user_id, new_role or Role(row["role"]), departments, companies)
            result = self._present_one(uow, uow.users.get(user_id))
            detail: dict[str, object] = {"changed": sorted(changes) + self._grant_keys(departments, companies)}
            if new_role is not None and new_role.value != row["role"]:
                detail["role"] = {"from": row["role"], "to": new_role.value}  # who was made (or stopped being) an admin
            self._audit.record(uow, actor, "user.update", "user", user_id, detail)

        logger.info("Admin %s updated user id=%s", actor.username, user_id)
        return result

    def reset_password(self, actor: CurrentUser, user_id: int, password: str) -> None:
        self._check_password(password)
        with self._uow_factory() as uow:
            if uow.users.set_password_hash(user_id, self._hasher.hash(password)) == 0:
                raise NotFoundError("User not found")
            self._audit.record(uow, actor, "user.reset_password", "user", user_id)
        logger.info("Admin %s reset password for user id=%s", actor.username, user_id)

    def delete(self, actor: CurrentUser, user_id: int) -> None:
        if user_id == actor.id:
            raise BadRequestError("You can't delete your own account")
        with self._uow_factory() as uow:
            uow.users.lock_role_changes()
            target = uow.users.get(user_id)
            if target and target["role"] == Role.ADMIN and target["active"] and uow.users.count_other_active_admins(user_id) == 0:
                raise BadRequestError(_LAST_ADMIN_ERROR)
            if uow.users.delete(user_id) == 0:
                raise NotFoundError("User not found")
            self._audit.record(uow, actor, "user.delete", "user", user_id, {"username": target["username"] if target else None})
        logger.info("Admin %s deleted user id=%s", actor.username, user_id)
