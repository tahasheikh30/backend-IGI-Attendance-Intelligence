"""Turns application errors into the HTTP responses the frontend expects: ``{"detail": "..."}``."""

import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.core.database import DatabaseBusyError
from app.exceptions import AppError

logger = logging.getLogger("attendance-api")


async def _app_error_handler(request: Request, exc: AppError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail}, headers=exc.headers or None)


async def _database_busy_handler(request: Request, exc: DatabaseBusyError) -> JSONResponse:
    logger.error("Database pool exhausted on %s %s", request.method, request.url.path)
    return JSONResponse(status_code=503, content={"detail": str(exc)}, headers={"Retry-After": "5"})


def register_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AppError, _app_error_handler)
    app.add_exception_handler(DatabaseBusyError, _database_busy_handler)
