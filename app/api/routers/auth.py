from fastapi import APIRouter, Request

from app.api.dependencies import AnyUser, Auth, ContainerDep
from app.api.schemas import ChangePasswordRequest, LoginRequest
from app.core.http import client_ip

router = APIRouter(prefix="/api", tags=["auth"])


@router.post("/auth/login")
def login(body: LoginRequest, request: Request, auth: Auth, container: ContainerDep) -> dict:
    ip = client_ip(request, container.settings.trusted_proxies)
    token = auth.login(ip, body.username, body.password)
    return {"access_token": token, "token_type": "bearer"}  # nosec B105 -- the OAuth token type, not a password


@router.post("/me/password")
def change_password(body: ChangePasswordRequest, request: Request, user: AnyUser, auth: Auth, container: ContainerDep) -> dict:
    """Any signed in account (every role) can change its own password. Answers with a new token, because the
    one used for this request stops working the moment the password changes."""
    ip = client_ip(request, container.settings.trusted_proxies)
    token = auth.change_password(user, ip, body.current_password, body.new_password)
    return {"access_token": token, "token_type": "bearer"}  # nosec B105 -- the OAuth token type, not a password


@router.get("/me")
def me(user: AnyUser) -> dict:
    """Who is signed in and what they can see, so the UI can hide admin-only navigation and the
    company switcher. Called once after login or refresh."""
    return user.to_dict()
