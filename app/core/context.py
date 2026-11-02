"""
Who is asking, for the audit trail.

The request middleware records where a request came from and gives it an id. Code several layers down
(a service writing an audit entry) reads it here instead of having a web request threaded through every
function signature. Outside a request (a command line tool, a test) the defaults apply.

Context variables follow the request onto the worker thread FastAPI runs synchronous routes on.
"""

from contextvars import ContextVar
from dataclasses import dataclass


@dataclass(frozen=True)
class RequestContext:
    ip: str | None = None
    request_id: str | None = None


_current: ContextVar[RequestContext] = ContextVar("request_context", default=RequestContext())


def current() -> RequestContext:
    return _current.get()


def set_current(context: RequestContext):
    """Make ``context`` current; returns a token to hand to ``reset``."""
    return _current.set(context)


def reset(token) -> None:
    _current.reset(token)
