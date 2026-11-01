"""
The date range a dashboard or report covers.

Whether the caller asked for a rolling "last N days" or a company pay period, it is
resolved here into one concrete ``TimeWindow`` that every query and PDF filters on, so
both selection modes give identical results for the same underlying dates.
"""

import datetime
from dataclasses import dataclass

from app.core.clock import Clock
from app.domain.pay_period import PayPeriod

DEFAULT_DAYS = 30


@dataclass(frozen=True)
class TimeWindow:
    start: str  # ISO date, inclusive
    end: str  # ISO date, inclusive
    period: str | None  # 'YYYY-MM' when chosen as a pay period, else None
    days: int | None  # the rolling length when chosen as a day count, else None
    label: str  # human readable ("Last 30 days" / "19 Aug - 18 Sep 2026")

    def to_payload(self) -> dict:
        """The three fields every windowed API response repeats."""
        return {"windowDays": self.days, "period": self.period, "windowLabel": self.label}


class WindowResolver:
    def __init__(self, clock: Clock, retention_days: int = 365) -> None:
        self._clock = clock
        self._retention_days = retention_days

    def cutoff(self, days: int) -> str:
        """The first day of a rolling window, never reaching back past the retention period."""
        days = min(days, self._retention_days)
        return (self._clock.today() - datetime.timedelta(days=days)).isoformat()

    def resolve(self, days: int | None = None, period: str | None = None) -> TimeWindow:
        """
        ``period`` wins when both are given: they are alternative ways to pick a window,
        not additive. Raises ValueError for a malformed period key.
        """
        if period:
            chosen = PayPeriod.parse(period)
            # `period` echoes back what the caller sent, as it always has.
            return TimeWindow(chosen.start, chosen.end, period, None, chosen.label)
        days = days or DEFAULT_DAYS
        return TimeWindow(
            start=self.cutoff(days),
            end=self._clock.today().isoformat(),
            period=None,
            days=days,
            label=f"Last {days} days",
        )
