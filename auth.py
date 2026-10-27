"""
Multi-user authentication & RBAC for the HR attendance tool.

Two roles:
  - "admin"   -- HR staff. Full access: every company/department, upload/
                 delete attendance data, manage other user accounts.
  - "manager" -- Department managers. Read-only, and only within the
                 (company, dept) pairs they've been explicitly granted in
                 user_department_access (see db.py). A manager with no
                 rows there is authenticated but sees nothing -- access
                 has to be granted per department by an admin, never
                 inferred from anything else.

There's no hardcoded fallback account anymore -- every login is checked
against the `users` table. The very first admin has to be created directly
against the database with bootstrap_admin.py, since there's no admin yet
to use the in-app "create user" panel to create one.
"""

import os
import time
import math
import logging
import datetime
from collections import defaultdict

import bcrypt
import jwt
from fastapi import HTTPException, Header, Request, Depends

from db import get_conn

logger = logging.getLogger("auth")

TOKEN_EXPIRE_HOURS = float(os.environ.get("TOKEN_EXPIRE_HOURS", "12"))
JWT_ALGORITHM = "HS256"

# Brute-force lockout: track failed attempts per client identifier
# in-memory. This resets on a restart and doesn't share state across
# multiple backend instances -- fine for a single small internal
# deployment; a horizontally-scaled deployment would need this backed
# by Redis or the database instead.
MAX_FAILED_ATTEMPTS = 5
LOCKOUT_SECONDS = 15 * 60
_failed_attempts: dict[str, list[float]] = defaultdict(list)


def _client_id(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _check_lockout(client_id: str):
    now = time.time()
    attempts = [t for t in _failed_attempts[client_id] if now - t < LOCKOUT_SECONDS]
    _failed_attempts[client_id] = attempts
    if len(attempts) >= MAX_FAILED_ATTEMPTS:
        retry_after = max(int(LOCKOUT_SECONDS - (now - attempts[0])), 1)
        # Retry-After stays in seconds (that's what the HTTP header is
        # defined in), but the human-readable message is rounded up to
        # whole minutes -- easier to read than a raw second count, and
        # rounding up means it never reports "0 minutes" while a lockout
        # is still active.
        retry_after_minutes = math.ceil(retry_after / 60)
        logger.warning("Login lockout in effect for client %s (retry in %ss)", client_id, retry_after)
        raise HTTPException(
            429,
            f"Too many failed login attempts. Try again in {retry_after_minutes} "
            f"minute{'s' if retry_after_minutes != 1 else ''}.",
            headers={"Retry-After": str(retry_after)},
        )


def _record_failure(client_id: str):
    _failed_attempts[client_id].append(time.time())


def _record_success(client_id: str):
    _failed_attempts.pop(client_id, None)


def _jwt_secret() -> str:
    secret = os.environ.get("JWT_SECRET")
    if not secret:
        raise RuntimeError(
            "JWT_SECRET is not set. Generate one with "
            "`python3 -c \"import secrets; print(secrets.token_hex(32))\"` "
            "and set it as an environment variable -- see the README's "
            "Deployment section."
        )
    return secret


MAX_PASSWORD_BYTES = 72  # bcrypt's hard limit


def hash_password(password: str) -> str:
    """Used by the user-management endpoints when creating a user or
    resetting a password -- never call bcrypt directly outside this file."""
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def _department_scope(conn, user_id: int) -> list[dict]:
    rows = conn.execute(
        "SELECT company, dept FROM user_department_access WHERE user_id = %s ORDER BY company, dept",
        (user_id,),
    ).fetchall()
    return [{"company": r["company"], "dept": r["dept"]} for r in rows]


def _company_scope(conn, user_id: int) -> list[str]:
    rows = conn.execute(
        "SELECT company FROM user_company_access WHERE user_id = %s ORDER BY company", (user_id,)
    ).fetchall()
    return [r["company"] for r in rows]


def login(request: Request, username: str, password: str) -> str:
    """Validates credentials against the users table and returns a signed JWT."""
    client_id = _client_id(request)
    _check_lockout(client_id)

    with get_conn() as conn:
        user = conn.execute("SELECT * FROM users WHERE username = %s", (username,)).fetchone()

    # bcrypt only looks at the first 72 bytes and (v5) refuses longer input: such a password can never be right.
    valid = (bool(user) and user["active"] and len(password.encode()) <= MAX_PASSWORD_BYTES
             and bcrypt.checkpw(password.encode(), user["password_hash"].encode()))

    if not valid:
        _record_failure(client_id)
        logger.warning("Failed login attempt for username=%r from client %s", username, client_id)
        # Re-check right away: if this failure is the one that just used
        # up the last allowed attempt, lock out on this same request
        # (raises 429) instead of returning a plain 401 and only locking
        # on a follow-up request -- the attempt that hits the limit is
        # the one that should get the lockout response.
        _check_lockout(client_id)
        raise HTTPException(401, "Incorrect username or password.")

    _record_success(client_id)
    logger.info("Successful login for username=%r (role=%s) from client %s", username, user["role"], client_id)
    expires = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=TOKEN_EXPIRE_HOURS)
    # The token only carries identity (uid/sub), never role or department
    # scope -- those are looked up fresh from the database on every
    # request (see get_current_user below), so deactivating a user or
    # changing their department access takes effect immediately instead
    # of only once their existing token happens to expire.
    payload = {"sub": username, "uid": user["id"], "exp": expires}
    return jwt.encode(payload, _jwt_secret(), algorithm=JWT_ALGORITHM)


def _decode_token(authorization: str) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Not authenticated.")
    token = authorization.removeprefix("Bearer ").strip()
    try:
        return jwt.decode(token, _jwt_secret(), algorithms=[JWT_ALGORITHM])
    except jwt.ExpiredSignatureError:
        raise HTTPException(401, "Session expired, please log in again.")
    except jwt.InvalidTokenError:
        raise HTTPException(401, "Invalid session, please log in again.")


def get_current_user(authorization: str = Header(None)) -> dict:
    """
    FastAPI dependency -- add `user: dict = Depends(auth.get_current_user)`
    to any route that needs a logged-in session and cares about role or
    scope. Returns:
        {id, username, name, role,
         companies: [company, ...],           # only meaningful for "hod"
         departments: [{company, dept}, ...]}  # only meaningful for "manager"
    Admins aren't scoped by either list -- see dept_scope_for /
    company_scope_for / assert_department_access below.
    """
    payload = _decode_token(authorization)
    with get_conn() as conn:
        user = conn.execute("SELECT * FROM users WHERE id = %s", (payload["uid"],)).fetchone()
        if not user or not user["active"]:
            raise HTTPException(401, "This account is no longer active. Contact an admin.")
        departments = _department_scope(conn, user["id"]) if user["role"] == "manager" else []
        companies = _company_scope(conn, user["id"]) if user["role"] == "hod" else []

    return {
        "id": user["id"],
        "username": user["username"],
        "name": user["name"],
        "role": user["role"],
        "companies": companies,
        "departments": departments,
    }


def require_auth(user: dict = Depends(get_current_user)) -> str:
    """
    Back-compat convenience for routes that only need to confirm *someone*
    is logged in and don't care about role -- returns just the username.
    Prefer get_current_user directly for anything that needs role- or
    department-based access control.
    """
    return user["username"]


def require_admin(user: dict = Depends(get_current_user)) -> dict:
    """FastAPI dependency for admin-only routes (uploads, user management)."""
    if user["role"] != "admin":
        raise HTTPException(403, "This action requires HR admin access.")
    return user


def dept_scope_for(user: dict) -> list[tuple[str, str]] | None:
    """
    Returns the (company, dept) list to pass as analytics_core's
    dept_scope for this user, or None if this user isn't scoped that way
    (admin, hod, or -- vacuously -- any role other than manager). Only
    ever non-None for role == "manager". Centralizes the role branch so
    route handlers don't have to repeat it.
    """
    if user["role"] != "manager":
        return None
    return [(d["company"], d["dept"]) for d in user["departments"]]


def company_scope_for(user: dict) -> list[str] | None:
    """
    Returns the company list to pass as analytics_core's company_scope
    for this user, or None if this user isn't scoped that way. Only ever
    non-None for role == "hod". Mutually exclusive with dept_scope_for by
    construction -- exactly one of the two (or neither, for admin) is
    non-None for any given user, since role determines which applies.
    """
    if user["role"] != "hod":
        return None
    return list(user["companies"])


def effective_company(user: dict, company: str | None) -> str | None:
    """The company a department drill-down should really be narrowed to. An HOD who holds exactly one company
    and did not name one means that company; everyone else keeps what they asked for."""
    if company is None and user["role"] == "hod" and len(user["companies"]) == 1:
        return user["companies"][0]
    return company


def assert_department_access(user: dict, dept: str, company: str | None):
    """Raises 403 if `user` isn't authorized to view this (company, dept).
    Admins always pass. HODs pass if the company matches one of their
    company grants (any department within it). Managers need an exact
    (company, dept) grant. Call this on every single-department drill-down
    route (department detail/report, employee detail/report) before doing
    any work, since those aren't naturally scoped by dept_scope_for /
    company_scope_for.

    company=None means "the caller did not say" (an HOD with a single company then gets that one);
    company="" means "a real employee with no company", which no HOD grant covers."""
    if user["role"] == "admin":
        return

    if user["role"] == "hod":
        if company is None:
            if len(user["companies"]) == 1:
                return
            raise HTTPException(400, "Please specify a company - you have access to more than one.")
        if company in user["companies"]:
            return
        raise HTTPException(403, "You don't have access to that company.")

    # manager
    company_norm = company or ""
    for d in user["departments"]:
        if d["dept"] == dept and (d["company"] or "") == company_norm:
            return
    raise HTTPException(403, "You don't have access to this department.")
