"""
Application errors.

Business code raises these instead of ``fastapi.HTTPException`` so the service
layer does not depend on the web framework. ``app.api.errors`` is the one place
that turns them into HTTP responses; the status code and ``{"detail": ...}``
body they produce are part of the API contract the frontend relies on.
"""


class AppError(Exception):
    """Base class: an expected, client-facing failure with an HTTP status."""

    status_code: int = 500

    def __init__(self, detail: str, *, headers: dict[str, str] | None = None) -> None:
        super().__init__(detail)
        self.detail = detail
        self.headers = headers or {}


class BadRequestError(AppError):
    status_code = 400


class AuthenticationError(AppError):
    status_code = 401


class PermissionDeniedError(AppError):
    status_code = 403


class NotFoundError(AppError):
    status_code = 404


class ConflictError(AppError):
    status_code = 409


class TooManyRequestsError(AppError):
    status_code = 429


class InvalidExportError(BadRequestError, ValueError):
    """An uploaded spreadsheet cannot be imported (wrong file type, missing columns, ...).

    Also a ``ValueError`` because the parsing code is usable on its own, outside
    a web request, where callers expect bad input to be a ``ValueError``.
    """
