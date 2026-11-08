"""
Authentication: passwords, session tokens, brute-force lockout, and the login / request
authentication flows that combine them.

There is no hardcoded fallback account: every login is checked against the ``users`` table.
"""

import datetime
import hashlib
import hmac
import logging
import secrets
import math
import threading
import time
from collections import deque
from collections.abc import Callable

import bcrypt
import jwt

from app.domain.access import CurrentUser, DepartmentGrant
from app.domain.roles import Role
from app.exceptions import AuthenticationError, BadRequestError, TooManyRequestsError
from app.repositories.unit_of_work import UnitOfWorkFactory
from app.services.audit import AuditService

logger = logging.getLogger("auth")

MIN_PASSWORD_LENGTH = 8


def check_new_password(password: str) -> None:
    """The rules every new password follows, whoever sets it (an admin or the account's owner)."""
    if len(password) < MIN_PASSWORD_LENGTH:
        raise BadRequestError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters")
    if len(password.encode()) > PasswordHasher.MAX_PASSWORD_BYTES:
        raise BadRequestError(f"Password must be at most {PasswordHasher.MAX_PASSWORD_BYTES} bytes")


class PasswordHasher:
    """bcrypt hashing. Nothing else in the app calls bcrypt directly."""

    MAX_PASSWORD_BYTES = 72  # bcrypt's hard limit: longer input is ignored (v4) or refused (v5)

    def __init__(self, rounds: int = 12) -> None:
        self._rounds = rounds

    def hash(self, password: str) -> str:
        return bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=self._rounds)).decode()

    def burn(self, password: str) -> None:
        """Spend the same time as a real check, for logins that name no usable account, so the
        response time does not reveal which usernames exist."""
        self.verify(password, self._decoy_hash)

    @property
    def _decoy_hash(self) -> str:
        if self.__dict__.get("_decoy") is None:
            self._decoy = self.hash("decoy-password-never-matches")
        return self._decoy

    def verify(self, password: str, hashed: str) -> bool:
        raw = password.encode()
        # A password beyond bcrypt's limit can never have been stored, so it can never match.
        return len(raw) <= self.MAX_PASSWORD_BYTES and bcrypt.checkpw(raw, hashed.encode())


class TokenService:
    """Signs and reads session tokens. A token carries identity only (never role or scope)."""

    ALGORITHM = "HS256"
    MIN_SECRET_LENGTH = 32  # an HS256 key shorter than this can be guessed offline from one token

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
        if len(self._secret) < self.MIN_SECRET_LENGTH:
            raise RuntimeError(f"JWT_SECRET is too short: use at least {self.MIN_SECRET_LENGTH} characters.")
        return self._secret

    @staticmethod
    def fingerprint(password_hash: str) -> str:
        """A short value that changes whenever the password does. Stored in the token, it makes a
        password change or reset sign out every session issued before it."""
        return hashlib.sha256(password_hash.encode()).hexdigest()[:16]

    def issue(self, user_id: int, username: str, password_hash: str) -> str:
        expires = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=self._expire_hours)
        # jti makes every login's token unique, so two sign-ins in the same second are separate sessions
        # (the per-session rate limit counts each on its own).
        payload = {
            "sub": username,
            "uid": user_id,
            "pwd": self.fingerprint(password_hash),
            "jti": secrets.token_hex(8),
            "exp": expires,
        }
        return jwt.encode(payload, self._signing_key(), algorithm=self.ALGORITHM)

    def read(self, authorization: str | None) -> dict:
        """The claims of the ``Authorization: Bearer ...`` header, or AuthenticationError."""
        if not authorization or not authorization.startswith("Bearer "):
            raise AuthenticationError("Not authenticated.")
        token = authorization.removeprefix("Bearer ").strip()
        try:
            return jwt.decode(
                token, self._signing_key(), algorithms=[self.ALGORITHM], options={"require": ["exp", "sub", "uid", "pwd"]}
            )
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
        account_throttle: LoginThrottle | None = None,
        audit: AuditService | None = None,
    ) -> None:
        self._audit = audit
        self._uow_factory = uow_factory
        self._hasher = hasher
        self._tokens = tokens
        self._throttle = throttle  # per client address
        # Per account, across all addresses: stops a botnet from guessing one user's password from
        # many IPs. Its limit is higher than the per-address one so that typing a wrong password a
        # few times cannot lock a colleague out for long.
        self._account_throttle = account_throttle or LoginThrottle(max_failures=10, lockout_seconds=15 * 60)

    def login(self, client_id: str, username: str, password: str) -> str:
        """Check credentials and return a signed token. Unknown user, wrong password and an
        inactive account all give the same answer, so a caller cannot tell which it was."""
        account_id = (username or "").strip().lower()
        self._throttle.check(client_id)
        self._account_throttle.check(account_id)

        with self._uow_factory() as uow:
            user = uow.users.get_by_username(username)

        if user and user["active"]:
            valid = self._hasher.verify(password, user["password_hash"])
        else:
            self._hasher.burn(password)
            valid = False
        if not valid:
            self._throttle.record_failure(client_id)
            self._account_throttle.record_failure(account_id)
            logger.warning("Failed login attempt for username=%r from client %s", username, client_id)
            self._record(
                "login.failed", user, {"username": (username or "")[:64]}
            )
            # Re-check at once: the failure that uses up the last allowed attempt gets the
            # lockout response itself, not a plain 401 followed by a lockout on the next request.
            try:
                self._throttle.check(client_id)
            except TooManyRequestsError:
                self._record("login.locked_out", None, {"username": (username or "")[:64]})
                raise
            raise AuthenticationError("Incorrect username or password.")

        self._throttle.record_success(client_id)
        self._account_throttle.record_success(account_id)
        logger.info("Successful login for username=%r (role=%s) from client %s", username, user["role"], client_id)
        self._record("login.success", user, {"role": user["role"]})
        return self._tokens.issue(user["id"], user["username"], user["password_hash"])

    def change_password(self, user: CurrentUser, client_id: str, current: str, new: str) -> str:
        """Let an account's owner set a new password, after proving they know the current one. Returns a fresh
        token: the old one (and every other session) stops working, because tokens are tied to the password."""
        account_id = user.username.strip().lower()
        self._throttle.check(client_id)
        self._account_throttle.check(account_id)  # guessing the current password is rate limited like logging in
        check_new_password(new)

        with self._uow_factory() as uow:
            row = uow.users.get(user.id)
            if not row or not row["active"]:
                raise AuthenticationError("This account is no longer active. Contact an admin.")
            if not self._hasher.verify(current, row["password_hash"]):
                self._throttle.record_failure(client_id)
                self._account_throttle.record_failure(account_id)
                self._record("password.change_failed", row, {})
                raise BadRequestError("Your current password is not correct.")
            if self._hasher.verify(new, row["password_hash"]):
                raise BadRequestError("Choose a password different from your current one.")
            new_hash = self._hasher.hash(new)
            uow.users.set_password_hash(user.id, new_hash)
            if self._audit is not None:
                self._audit.record(uow, user, "user.change_password", "user", user.id)

        self._throttle.record_success(client_id)
        self._account_throttle.record_success(account_id)
        logger.info("User %s changed their own password", user.username)
        return self._tokens.issue(user.id, user.username, new_hash)

    def _record(self, action: str, user: dict | None, detail: dict) -> None:
        """Audit a sign-in event. ``user`` is the matched account when there is one (never for an unknown name)."""
        if self._audit is not None:
            self._audit.record_event(
                action,
                actor_id=user["id"] if user else None,
                actor_name=user["username"] if user else None,
                target_type="user" if user else None,
                target_id=user["id"] if user else None,
                detail=detail,
            )

    def authenticate(self, authorization: str | None) -> CurrentUser:
        """The account behind an ``Authorization`` header, with its grants read fresh from the
        database, so deactivating a user or changing their access applies at once."""
        claims = self._tokens.read(authorization)
        with self._uow_factory() as uow:
            user = uow.users.get(claims.get("uid"))
            if not user or not user["active"]:
                raise AuthenticationError("This account is no longer active. Contact an admin.")
            if not hmac.compare_digest(str(claims["pwd"]), self._tokens.fingerprint(user["password_hash"])):
                raise AuthenticationError("Your password changed, please log in again.")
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
