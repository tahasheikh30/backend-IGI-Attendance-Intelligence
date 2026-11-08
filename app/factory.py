import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.errors import register_exception_handlers
from app.api.routers import (
    analytics,
    audit,
    auth,
    data_status,
    departments,
    employees,
    health,
    overview,
    periods,
    preferences,
    uploads,
    users,
)
from app.config import Settings
from app.container import Container
from app.middleware.error_handling import CatchAllErrorMiddleware
from app.middleware.nul_guard import NulGuardMiddleware
from app.middleware.rate_limit import RateLimitMiddleware
from app.middleware.request_context import RequestContextMiddleware
from app.middleware.security_headers import SecurityHeadersMiddleware

logger = logging.getLogger("attendance-api")

# Registration order is the match order for routes that could shadow each other, so each router
# keeps its own literal-before-parameter ordering (see departments.py and employees.py).
ROUTERS = (
    health, auth, preferences, uploads, data_status, periods, overview, departments, employees, analytics, users, audit,
)


def create_app(container: Container | None = None) -> FastAPI:
    """Build the application. Pass a ``Container`` to control its dependencies (tests do); by
    default one is built from the environment."""
    container = container or Container(Settings.from_env())
    settings = container.settings

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        container.database.init_schema()  # idempotent; also fails fast if the database is unreachable
        container.audit_anchor.start()  # records the audit log's head now and then on a schedule
        yield
        container.close()

    docs = {} if settings.enable_docs else {"docs_url": None, "redoc_url": None, "openapi_url": None}
    app = FastAPI(title="Attendance Intelligence API", lifespan=lifespan, **docs)
    app.state.container = container
    register_exception_handlers(app)

    if settings.cors_allows_any_origin:
        logger.warning(
            "CORS_ORIGINS is '*' -- allowing requests from any origin. Set it to your frontend's real "
            "domain(s) before this handles production traffic."
        )
    elif not settings.cors_origins:
        logger.warning(
            "CORS_ORIGINS is not set -- browsers on other origins are blocked. Set it to your "
            "frontend's domain(s), comma separated."
        )

    # add_middleware() stacks outward-in: the LAST one added is the OUTERMOST (first to see a request,
    # last to touch a response). CORS goes last so it wraps everything, error responses included, and
    # always answers preflight OPTIONS requests and attaches Access-Control-* headers.
    app.add_middleware(NulGuardMiddleware)  # innermost: the refusal still gets the security headers
    app.add_middleware(CatchAllErrorMiddleware)
    app.add_middleware(RequestContextMiddleware, trusted_proxies=settings.trusted_proxies)
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(
        RateLimitMiddleware,
        limiter=container.rate_limiter,
        session_limiter=container.session_limiter,
        trusted_proxies=settings.trusted_proxies,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_origins),
        allow_methods=["*"],
        allow_headers=["*"],
    )

    for module in ROUTERS:
        app.include_router(module.router)
    return app
