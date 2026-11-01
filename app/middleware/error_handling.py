import logging

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

logger = logging.getLogger("attendance-api")

GENERIC_ERROR_MESSAGE = "Something went wrong. Please try again."


def internal_error_response() -> JSONResponse:
    return JSONResponse(status_code=500, content={"detail": GENERIC_ERROR_MESSAGE})


class CatchAllErrorMiddleware(BaseHTTPMiddleware):
    """
    Turns an unexpected exception into the generic 500 INSIDE the other middleware, so that response
    still gets the security and CORS headers. (Starlette's own handler for ``Exception`` runs outside
    all of them, which makes a browser report a network error instead of showing the message.)

    Expected errors (bad input, missing records, failed auth) are raised as ``AppError`` /
    ``HTTPException`` and handled by exception handlers before they can get here. The client never
    sees a stack trace or an internal path; the details go to the log.
    """

    async def dispatch(self, request, call_next):
        try:
            return await call_next(request)
        except Exception:
            logger.exception("Unhandled error on %s %s", request.method, request.url.path)
            return internal_error_response()
