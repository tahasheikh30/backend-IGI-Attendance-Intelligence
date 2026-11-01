import logging
import threading
import time
from collections import deque
from collections.abc import Callable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from app.core.http import client_ip

logger = logging.getLogger("security")

HEALTH_PATH = "/api/health"


class SlidingWindowLimiter:
    """
    Allows ``limit`` hits per client per rolling ``window_seconds``.

    Kept in this process's memory (reset on restart, not shared across instances): a blunt guard
    against scripted abuse of a small internal tool, not a precise quota. Scaling out needs Redis.
    Hits that were refused still count, so a client that keeps hammering stays blocked.
    """

    def __init__(self, limit: int, window_seconds: int, now: Callable[[], float] = time.monotonic) -> None:
        self.limit = limit
        self.window_seconds = window_seconds
        self._now = now
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def hit(self, key: str) -> bool:
        """Record a request; return True if it is within the limit."""
        now = self._now()
        with self._lock:
            hits = self._hits.setdefault(key, deque())
            while hits and now - hits[0] >= self.window_seconds:
                hits.popleft()
            hits.append(now)
            allowed = len(hits) <= self.limit
            self._evict_idle(now)
        return allowed

    def _evict_idle(self, now: float) -> None:
        """Forget clients with no recent hits so the table cannot grow without bound. Runs only
        once the table is large, so the common request pays nothing."""
        if len(self._hits) < 1024:
            return
        for key in [k for k, h in self._hits.items() if not h or now - h[-1] >= self.window_seconds]:
            del self._hits[key]

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Applies one limiter to every route, except the platform's own health polling."""

    def __init__(self, app, limiter: SlidingWindowLimiter, trusted_proxies: int = 1) -> None:
        super().__init__(app)
        self._limiter = limiter
        self._trusted_proxies = trusted_proxies

    async def dispatch(self, request, call_next):
        if request.url.path == HEALTH_PATH:
            return await call_next(request)

        ip = client_ip(request, self._trusted_proxies)
        if not self._limiter.hit(ip):
            logger.warning("Rate limit exceeded for %s on %s", ip, request.url.path)
            return JSONResponse(
                {"detail": "Too many requests. Please slow down and try again shortly."},
                status_code=429,
                headers={"Retry-After": str(self._limiter.window_seconds)},
            )
        return await call_next(request)
