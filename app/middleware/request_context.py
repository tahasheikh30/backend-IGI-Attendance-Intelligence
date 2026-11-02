import re
import uuid

from starlette.types import ASGIApp, Receive, Scope, Send

from app.core import context
from app.core.http import client_ip
from starlette.requests import Request

_SAFE_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class RequestContextMiddleware:
    """
    Gives every request an id and records where it came from, for the audit log. A caller may supply
    ``X-Request-ID`` (handy behind a proxy that sets one) but only a short, plain value is kept, so it can
    never inject anything odd into a log. The id is sent back in the response header.
    """

    def __init__(self, app: ASGIApp, trusted_proxies: int = 1) -> None:
        self.app = app
        self._trusted_proxies = trusted_proxies

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        supplied = request.headers.get("x-request-id", "")
        request_id = supplied if _SAFE_ID.match(supplied) else uuid.uuid4().hex
        token = context.set_current(context.RequestContext(ip=client_ip(request, self._trusted_proxies), request_id=request_id))

        async def send_with_id(message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                headers.append((b"x-request-id", request_id.encode()))
                message["headers"] = headers
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        finally:
            context.reset(token)
