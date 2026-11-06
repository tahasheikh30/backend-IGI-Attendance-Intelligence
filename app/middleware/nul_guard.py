"""Refuses a NUL character (byte 0x00) in the URL path or query string with a 400.

PostgreSQL cannot store NUL in text, so such a value used to reach the database driver and come back as a 500.
Request bodies are checked by the schemas (app.api.schemas.RequestBody); this covers everything in the URL.
"""
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

_MESSAGE = "The request contains an invalid character."


class NulGuardMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            query = scope.get("query_string", b"")
            raw_path = scope.get("raw_path") or b""
            if "\x00" in scope.get("path", "") or b"\x00" in query or b"%00" in query.lower() or b"%00" in raw_path.lower():
                await JSONResponse(status_code=400, content={"detail": _MESSAGE})(scope, receive, send)
                return
        await self.app(scope, receive, send)
