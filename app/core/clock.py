"""
The source of "today" and "now".

Code that depends on the date takes a ``Clock`` instead of calling
``datetime.date.today()`` itself, so it can be tested at any date without
monkey-patching the ``datetime`` module.
"""

import datetime
from typing import Protocol


class Clock(Protocol):
    def today(self) -> datetime.date: ...

    def now(self) -> datetime.datetime: ...


class SystemClock:
    """The real wall clock (server local time, as the app has always used)."""

    def today(self) -> datetime.date:
        return datetime.date.today()

    def now(self) -> datetime.datetime:
        return datetime.datetime.now()


class FixedClock:
    """A clock stopped at a given day, for tests."""

    def __init__(self, today: datetime.date | str, now: datetime.datetime | None = None) -> None:
        self._today = datetime.date.fromisoformat(today) if isinstance(today, str) else today
        self._now = now or datetime.datetime.combine(self._today, datetime.time(12, 0))

    def today(self) -> datetime.date:
        return self._today

    def now(self) -> datetime.datetime:
        return self._now
