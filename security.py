"""
Cross-cutting security middleware: response security headers and a
lightweight per-IP rate limiter applied to every route.

This is a small internal tool (single pre-provisioned HR account, deployed
behind Railway/Render + Vercel), so these are implemented as simple
in-process, dependency-free middleware rather than pulling in a separate
service (Redis-backed limiter, external WAF, etc). If this ever moves to
multi-instance horizontal scaling, the in-memory state below would need to
move to a shared store (Redis) -- the same caveat already noted for
auth.py's login lockout.
"""

import time
import logging
from collections import defaultdict

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

logger = logging.getLogger("security")


# ---------------------------------------------------------------------
# Security headers
# ---------------------------------------------------------------------
class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        # This API only ever returns JSON/PDF, never HTML it renders itself,
        # so a strict default-src 'none' is safe -- there's no first-party
        # page here that needs to load scripts/styles/fonts/images.
        response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
        # HSTS only takes effect once a request has reached the app over
        # HTTPS, which is the case here since Railway/Render/Vercel all
        # terminate TLS in front of the app. Browsers ignore this header
        # over plain HTTP, so it's harmless to always send.
        response.headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains"
        return response


# ---------------------------------------------------------------------
# General-purpose rate limiting -- separate from auth.py's login lockout
# (which is stricter and login-specific). This is a blunt per-IP sliding
# window across all routes, meant to blunt scripted abuse/DoS attempts
# against an internal tool, not to act as a precise API quota system.
# ---------------------------------------------------------------------
RATE_LIMIT_REQUESTS = 120        # requests
RATE_LIMIT_WINDOW_SECONDS = 60   # per rolling minute, per client IP

_request_log: dict[str, list[float]] = defaultdict(list)


def _client_ip(request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


class RateLimitMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        # Health checks are polled frequently by the platform itself --
        # exempt them so infra polling never trips this.
        if request.url.path == "/api/health":
            return await call_next(request)

        ip = _client_ip(request)
        now = time.time()
        window = [t for t in _request_log[ip] if now - t < RATE_LIMIT_WINDOW_SECONDS]
        window.append(now)
        _request_log[ip] = window

        if len(window) > RATE_LIMIT_REQUESTS:
            logger.warning("Rate limit exceeded for %s on %s", ip, request.url.path)
            return JSONResponse(
                {"detail": "Too many requests. Please slow down and try again shortly."},
                status_code=429,
                headers={"Retry-After": str(RATE_LIMIT_WINDOW_SECONDS)},
            )
        return await call_next(request)
