"""
Authentication: passwords, session tokens, brute-force lockout, and the login / request
authentication flows that combine them.

There is no hardcoded fallback account: every login is checked against the ``users`` table.
"""

import datetime
import logging
import math
import threading
import time
from collections import deque
from collections.abc import Callable

import bcrypt
import jwt

from app.domain.access import CurrentUser, DepartmentGrant
from app.domain.roles import Role
from app.exceptions import AuthenticationError, TooManyRequestsError
from app.repositories.unit_of_work import UnitOfWorkFactory

logger = logging.getLogger("auth")


class PasswordHasher:
    """bcrypt hashing. Nothing else in the app calls bcrypt directly."""

    MAX_PASSWORD_BYTES = 72  # bcrypt's hard limit: longer input is ignored (v4) or refused (v5)

    def __init__(self, rounds: int = 12) -> None:
        self._rounds = rounds

    def hash(self, password: str) -> str:
        return bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=self._rounds)).decode()

    def verify(self, password: str, hashed: str) -> bool:
        raw = password.encode()
        # A password beyond bcrypt's limit can never have been stored, so it can never match.
        return len(raw) <= self.MAX_PASSWORD_BYTES and bcrypt.checkpw(raw, hashed.encode())


class TokenService:
    """Signs and reads session tokens. A token carries identity only (never role or scope)."""

    ALGORITHM = "HS256"

    def __init__(self, secret: str | None, expire_hours: float) -> None:
        self._secret = secret
        self._expire_hours = expire_hours

    def _signing_key(self) -> str:
        if not self._secret:
            raise RuntimeError(
                "JWT_SECRET is not set. Generate one with "
                '`python3 -c "import secrets; print(secrets.token_hex(32))"` '
                "and set it as an environment variable -- see the README's Deployment section."
            )
        return self._secret

    def issue(self, user_id: int, username: str) -> str:
        expires = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=self._expire_hours)
        payload = {"sub": username, "uid": user_id, "exp": expires}
        return jwt.encode(payload, self._signing_key(), algorithm=self.ALGORITHM)

    def read(self, authorization: str | None) -> dict:
        """The claims of the ``Authorization: Bearer ...`` header, or AuthenticationError."""
        if not authorization or not authorization.startswith("Bearer "):
            raise AuthenticationError("Not authenticated.")
        token = authorization.removeprefix("Bearer ").strip()
        try:
            return jwt.decode(token, self._signing_key(), algorithms=[self.ALGORITHM])
        except jwt.ExpiredSignatureError:
            raise AuthenticationError("Session expired, please log in again.") from None
        except jwt.InvalidTokenError:
            raise AuthenticationError("Invalid session, please log in again.") from None


class LoginThrottle:
    """
    Locks a client out after too many failed logins within the lockout window.

    State is in this process's memory: it resets on restart and is not shared between
    instances. That is fine for one small internal deployment; scaling out needs it in
    Redis or the database.
    """

    def __init__(
        self,
        max_failures: int = 5,
        lockout_seconds: int = 15 * 60,
        now: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max_failures = max_failures
        self._lockout_seconds = lockout_seconds
        self._now = now
        self._failures: dict[str, deque[float]] = {}
        self._lock = threading.Lock()  # logins run on worker threads

    def check(self, client_id: str) -> None:
        """Raise 429 if this client is currently locked out."""
        now = self._now()
        with self._lock:
            attempts = self._failures.get(client_id)
            if attempts is None:
                return
            while attempts and now - attempts[0] >= self._lockout_seconds:
                attempts.popleft()
            if not attempts:
                del self._failures[client_id]
                return
            if len(attempts) < self._max_failures:
                return
            retry_after = max(int(self._lockout_seconds - (now - attempts[0])), 1)

        # Retry-After stays in seconds (what the header is defined in); the message rounds up to
        # whole minutes, which reads better and never says "0 minutes" while a lockout is active.
        minutes = math.ceil(retry_after / 60)
        logger.warning("Login lockout in effect for client %s (retry in %ss)", client_id, retry_after)
        raise TooManyRequestsError(
            f"Too many failed login attempts. Try again in {minutes} minute{'s' if minutes != 1 else ''}.",
            headers={"Retry-After": str(retry_after)},
        )

    def record_failure(self, client_id: str) -> None:
        with self._lock:
            self._failures.setdefault(client_id, deque()).append(self._now())

    def record_success(self, client_id: str) -> None:
        with self._lock:
            self._failures.pop(client_id, None)

    def reset(self) -> None:
        with self._lock:
            self._failures.clear()


class AuthService:
    def __init__(
        self,
        uow_factory: UnitOfWorkFactory,
        hasher: PasswordHasher,
        tokens: TokenService,
        throttle: LoginThrottle,
    ) -> None:
        self._uow_factory = uow_factory
        self._hasher = hasher
        self._tokens = tokens
        self._throttle = throttle

    def login(self, client_id: str, username: str, password: str) -> str:
        """Check credentials and return a signed token. Unknown user, wrong password and an
        inactive account all give the same answer, so a caller cannot tell which it was."""
        self._throttle.check(client_id)

        with self._uow_factory() as uow:
            user = uow.users.get_by_username(username)

        valid = bool(user) and user["active"] and self._hasher.verify(password, user["password_hash"])
        if not valid:
            self._throttle.record_failure(client_id)
            logger.warning("Failed login attempt for username=%r from client %s", username, client_id)
            # Re-check at once: the failure that uses up the last allowed attempt gets the
            # lockout response itself, not a plain 401 followed by a lockout on the next request.
            self._throttle.check(client_id)
            raise AuthenticationError("Incorrect username or password.")

        self._throttle.record_success(client_id)
        logger.info("Successful login for username=%r (role=%s) from client %s", username, user["role"], client_id)
        return self._tokens.issue(user["id"], username)

    def authenticate(self, authorization: str | None) -> CurrentUser:
        """The account behind an ``Authorization`` header, with its grants read fresh from the
        database, so deactivating a user or changing their access applies at once."""
        claims = self._tokens.read(authorization)
        with self._uow_factory() as uow:
            user = uow.users.get(claims.get("uid"))
            if not user or not user["active"]:
                raise AuthenticationError("This account is no longer active. Contact an admin.")
            role = Role(user["role"])
            departments = uow.users.department_grants(user["id"]) if role is Role.MANAGER else []
            companies = uow.users.company_grants(user["id"]) if role is Role.HOD else []

        return CurrentUser(
            id=user["id"],
            username=user["username"],
            name=user["name"],
            role=role,
            companies=tuple(companies),
            departments=tuple(DepartmentGrant(d.company, d.dept) for d in departments),
        )
