"""Account management. Every route is admin only."""

from fastapi import APIRouter

from app.api.dependencies import Admin, Users
from app.api.schemas import CreateUserRequest, ResetPasswordRequest, UpdateUserRequest

router = APIRouter(prefix="/api/users", tags=["users"])


@router.get("")
def list_users(admin: Admin, users: Users) -> list[dict]:
    return users.list_users()


@router.post("")
def create_user(body: CreateUserRequest, admin: Admin, users: Users) -> dict:
    return users.create(
        admin,
        username=body.username,
        name=body.name,
        password=body.password,
        role=body.role,
        departments=[d.to_domain() for d in body.departments],
        companies=body.companies,
    )


@router.patch("/{user_id}")
def update_user(user_id: int, body: UpdateUserRequest, admin: Admin, users: Users) -> dict:
    return users.update(
        admin,
        user_id,
        name=body.name,
        role=body.role,
        active=body.active,
        departments=None if body.departments is None else [d.to_domain() for d in body.departments],
        companies=body.companies,
    )


@router.post("/{user_id}/reset-password")
def reset_password(user_id: int, body: ResetPasswordRequest, admin: Admin, users: Users) -> dict:
    users.reset_password(admin, user_id, body.password)
    return {"ok": True}


@router.delete("/{user_id}")
def delete_user(user_id: int, admin: Admin, users: Users) -> dict:
    users.delete(admin, user_id)
    return {"deleted": user_id}
