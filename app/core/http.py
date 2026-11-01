from typing import Protocol


class _HasClientAndHeaders(Protocol):
    headers: ...
    client: ...


def client_ip(request: _HasClientAndHeaders, trusted_proxies: int = 1) -> str:
    """
    The address a request came from, used to key the login lockout and the rate limiter.

    Each trusted reverse proxy appends the address it received the connection from to
    ``X-Forwarded-For``. A client can put anything at the START of that header, so the entries to
    believe are the last ``trusted_proxies`` ones: the client is ``trusted_proxies`` entries from the
    right. With no trusted proxy, or a header shorter than that, the socket peer is used instead.
    """
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded and trusted_proxies > 0:
        entries = [part.strip() for part in forwarded.split(",") if part.strip()]
        if len(entries) >= trusted_proxies:
            return entries[-trusted_proxies]
    return request.client.host if request.client else "unknown"
