"""
Authentication for a single pre-provisioned account (this is an internal
HR tool, not a multi-user system with signup). Two things worth reading
before touching this file:

1. HR_PASSWORD_HASH below is a bcrypt hash of the default password this
   app was built with. Hardcoding a *hash* (not the plaintext) as a
   fallback means the app works out of the box, but anyone with read
   access to this source can attempt to crack that hash offline. Before
   this touches real HR data in production, set HR_USERNAME and
   HR_PASSWORD_HASH as environment variables instead (see .env.example)
   -- that overrides these fallbacks and keeps the real credential out
   of source control entirely.

2. JWT_SECRET has NO safe hardcoded fallback -- it's the key that signs
   every session token, so a hardcoded value would mean anyone reading
   this file could forge a valid login. It's read lazily (only when a
   token is actually issued or checked) so /api/health still works
   without it, but auth itself will hard-fail with a clear error until
   it's set. Generate one with:
       python3 -c "import secrets; print(secrets.token_hex(32))"
"""

import os
import time
import datetime
from collections import defaultdict

import bcrypt
import jwt
from fastapi import HTTPException, Header, Request

HR_USERNAME = os.environ.get("HR_USERNAME", "hr-mode")
# Default hash is for "Life@IGI9" -- see module docstring above.
HR_PASSWORD_HASH = os.environ.get(
    "HR_PASSWORD_HASH",
    "$2b$12$a2GC1ZDSh.kmlyx/molBgO3PuVkTkKIyib5rayeLzzSbt.zZy6DMG",
)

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
        retry_after = int(LOCKOUT_SECONDS - (now - attempts[0]))
        raise HTTPException(
            429,
            f"Too many failed login attempts. Try again in {max(retry_after, 1)} seconds.",
            headers={"Retry-After": str(max(retry_after, 1))},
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


def login(request: Request, username: str, password: str) -> str:
    """Validates credentials and returns a signed JWT, or raises HTTPException."""
    client_id = _client_id(request)
    _check_lockout(client_id)

    valid_username = username == HR_USERNAME
    valid_password = bcrypt.checkpw(password.encode(), HR_PASSWORD_HASH.encode())

    if not (valid_username and valid_password):
        _record_failure(client_id)
        raise HTTPException(401, "Incorrect username or password.")

    _record_success(client_id)
    expires = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=TOKEN_EXPIRE_HOURS)
    payload = {"sub": username, "exp": expires}
    return jwt.encode(payload, _jwt_secret(), algorithm=JWT_ALGORITHM)


def require_auth(authorization: str = Header(None)) -> str:
    """
    FastAPI dependency -- add `user: str = Depends(require_auth)` to any
    route that needs a logged-in session. Returns the username on success.
    """
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Not authenticated.")
    token = authorization.removeprefix("Bearer ").strip()
    try:
        payload = jwt.decode(token, _jwt_secret(), algorithms=[JWT_ALGORITHM])
    except jwt.ExpiredSignatureError:
        raise HTTPException(401, "Session expired, please log in again.")
    except jwt.InvalidTokenError:
        raise HTTPException(401, "Invalid session, please log in again.")
    return payload["sub"]
