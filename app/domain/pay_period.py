"""
The company pay period runs from the 19th of one month through the 18th of the next
(e.g. 19 Aug - 18 Sep), not a calendar month. A period is identified by a ``'YYYY-MM'``
key naming the month whose 19th opens it: ``'2026-08'`` is 2026-08-19 .. 2026-09-18.

Choosing a period is an alternative to the rolling "last N days" window, not a
replacement: both are just ways to pick a (start, end) range (see ``app.domain.window``).
"""

import datetime
from dataclasses import dataclass
from typing import ClassVar

from app.core.clock import Clock


@dataclass(frozen=True)
class PayPeriod:
    year: int
    month: int

    START_DAY: ClassVar[int] = 19

    def __post_init__(self) -> None:
        # An impossible year/month (month 13, year 0, ...) can never become a PayPeriod:
        # building either end of it raises ValueError.
        _ = (self.start_date, self.end_date)

    @classmethod
    def parse(cls, key: str) -> "PayPeriod":
        """``'2026-08'`` -> PayPeriod. Raises ValueError naming the bad key."""
        try:
            year, month = (int(part) for part in key.split("-"))
            return cls(year, month)
        except (ValueError, TypeError):
            raise ValueError(f"Invalid period key: {key!r} (expected 'YYYY-MM')") from None

    @classmethod
    def containing(cls, day: datetime.date) -> "PayPeriod":
        """The period a calendar date falls in."""
        if day.day >= cls.START_DAY:
            return cls(day.year, day.month)
        previous_month_end = day.replace(day=1) - datetime.timedelta(days=1)
        return cls(previous_month_end.year, previous_month_end.month)

    @property
    def key(self) -> str:
        return f"{self.year:04d}-{self.month:02d}"

    @property
    def start_date(self) -> datetime.date:
        return datetime.date(self.year, self.month, self.START_DAY)

    @property
    def end_date(self) -> datetime.date:
        year, month = (self.year, self.month + 1) if self.month < 12 else (self.year + 1, 1)
        return datetime.date(year, month, self.START_DAY - 1)

    @property
    def start(self) -> str:
        return self.start_date.isoformat()

    @property
    def end(self) -> str:
        return self.end_date.isoformat()

    @property
    def bounds(self) -> tuple[str, str]:
        return self.start, self.end

    @property
    def label(self) -> str:
        return f"{self.start_date:%d %b} – {self.end_date:%d %b %Y}"

    def previous(self) -> "PayPeriod":
        return PayPeriod(self.year - 1, 12) if self.month == 1 else PayPeriod(self.year, self.month - 1)

    def to_dict(self) -> dict:
        return {"key": self.key, "label": self.label, "start": self.start, "end": self.end}


class PayPeriodCalendar:
    """Pay periods relative to today, for the period picker."""

    def __init__(self, clock: Clock) -> None:
        self._clock = clock

    def current(self) -> PayPeriod:
        return PayPeriod.containing(self._clock.today())

    def recent(self, count: int = 15) -> list[PayPeriod]:
        """The last ``count`` periods, most recent (the current, possibly unfinished one) first."""
        period = self.current()
        periods = []
        for _ in range(count):
            periods.append(period)
            period = period.previous()
        return periods
