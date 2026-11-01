from typing import Protocol


class _HasClientAndHeaders(Protocol):
    headers: ...
    client: ...


def client_ip(request: _HasClientAndHeaders) -> str:
    """
    The address a request came from: the first ``X-Forwarded-For`` entry when behind a
    proxy, otherwise the socket peer. Used to key the login lockout and the rate limiter.

    Note: the first entry is whatever the client sent unless every proxy in front of the app
    overwrites it. Anyone who can reach the app directly can therefore choose their own key,
    so the limits are a speed bump behind a trusted proxy, not a hard guarantee.
    """
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"
