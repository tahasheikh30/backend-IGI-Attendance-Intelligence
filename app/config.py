"""
Runtime configuration, read once from the environment.

``Settings`` is an immutable value object so it can be passed around and
overridden in tests without touching ``os.environ``. Nothing here connects to
anything: a missing ``DATABASE_URL`` or ``JWT_SECRET`` is reported by the
component that needs it, at the moment it first does, so the process can still
boot and answer ``/api/health``.
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass

MEGABYTE = 1024 * 1024


def _parse_origins(raw: str) -> tuple[str, ...]:
    """'*' allows every origin; otherwise a comma separated allow-list. Nothing at all allows none."""
    if raw.strip() == "*":
        return ("*",)
    return tuple(o.strip() for o in raw.split(",") if o.strip())


@dataclass(frozen=True)
class Settings:
    database_url: str | None = None
    jwt_secret: str | None = None
    token_expire_hours: float = 12.0
    cors_origins: tuple[str, ...] = ()  # no cross-origin browser access unless CORS_ORIGINS names the frontend
    # How many reverse proxies sit in front of the app and append to X-Forwarded-For (Render and
    # Railway: one). The client address is read that many entries from the RIGHT, the part a client
    # cannot forge. 0 ignores the header and uses the socket peer (right when exposed directly).
    trusted_proxies: int = 1
    enable_docs: bool = False  # the interactive API docs (/docs, /redoc, /openapi.json) map every endpoint for an attacker

    # Database pool. psycopg2 keeps at most `db_pool_min` idle connections open
    # and never opens more than `db_pool_max`; callers beyond that wait up to
    # `db_acquire_timeout` seconds for a free one instead of failing.
    db_pool_min: int = 1
    db_pool_max: int = 10
    db_acquire_timeout: float = 30.0

    max_upload_bytes: int = 25 * MEGABYTE  # generous for an attendance export, guards against abuse
    retention_days: int = 365  # how far back a rolling "last N days" window may reach

    # Two limits, both per rolling window. Per signed-in session: generous for a person using the
    # dashboard (about 5 requests per page) yet a ceiling for a script. Per client IP: a much higher
    # backstop, because a whole office can sit behind one address and must not throttle each other.
    rate_limit_requests: int = 300  # per session (the Authorization header) ...
    rate_limit_ip_requests: int = 2000  # ... and per client IP
    rate_limit_window_seconds: int = 60
    cache_max_entries: int = 512
    cache_ttl_seconds: float = 600.0
    data_version_refresh_seconds: float = 2.0
    # Audit log anchoring: every this-many minutes (and at startup) the chain is verified and its newest
    # hash is logged and, if `audit_anchor_path` is set, appended to that file. 0 turns it off.
    audit_anchor_interval_minutes: float = 60.0
    audit_anchor_path: str | None = None
    max_failed_logins: int = 5
    lockout_seconds: int = 15 * 60

    @property
    def cors_allows_any_origin(self) -> bool:
        return self.cors_origins == ("*",)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env
        return cls(
            database_url=env.get("DATABASE_URL"),
            jwt_secret=env.get("JWT_SECRET"),
            token_expire_hours=float(env.get("TOKEN_EXPIRE_HOURS", "12")),
            cors_origins=_parse_origins(env.get("CORS_ORIGINS", "")),
            trusted_proxies=int(env.get("TRUSTED_PROXIES", "1")),
            rate_limit_requests=int(env.get("RATE_LIMIT_PER_SESSION", "300")),
            rate_limit_ip_requests=int(env.get("RATE_LIMIT_PER_IP", "2000")),
            enable_docs=env.get("ENABLE_DOCS", "").strip().lower() in ("1", "true", "yes"),
            audit_anchor_interval_minutes=float(env.get("AUDIT_ANCHOR_INTERVAL_MINUTES", "60")),
            audit_anchor_path=(env.get("AUDIT_ANCHOR_PATH") or "").strip() or None,
            db_pool_min=int(env.get("DB_POOL_MIN", "1")),
            db_pool_max=int(env.get("DB_POOL_MAX", "10")),
            db_acquire_timeout=float(env.get("DB_ACQUIRE_TIMEOUT", "30")),
        )
