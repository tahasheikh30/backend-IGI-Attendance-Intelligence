from app.domain.pay_period import PayPeriodCalendar


class PeriodService:
    """The pay periods offered by the period picker, most recent first."""

    def __init__(self, calendar: PayPeriodCalendar) -> None:
        self._calendar = calendar

    def recent(self, count: int = 15) -> list[dict]:
        return [period.to_dict() for period in self._calendar.recent(count)]
