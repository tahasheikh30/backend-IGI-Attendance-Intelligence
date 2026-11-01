"""The date window a page covers: a rolling day count or a pay period, resolved to one concrete range.
"Today" is frozen at 2026-10-26 (a Monday) by a FixedClock."""
import datetime

import pytest

from app.config import Settings
from app.core.clock import FixedClock
from app.domain.window import TimeWindow, WindowResolver
from tests.conftest import FROZEN_TODAY

TODAY = datetime.date.fromisoformat(FROZEN_TODAY)


def iso(offset):
    return (TODAY - datetime.timedelta(days=offset)).isoformat()


def resolver(on=FROZEN_TODAY):
    return WindowResolver(FixedClock(on), Settings().retention_days)


def resolve(days=None, period=None, on=FROZEN_TODAY):
    return resolver(on).resolve(days, period)


class TestCutoff:
    def test_is_that_many_days_before_today(self):
        assert resolver().cutoff(30) == iso(30)
        assert resolver().cutoff(1) == iso(1)
        assert resolver().cutoff(0) == iso(0)

    def test_is_capped_at_the_retention_period(self):
        assert resolver().cutoff(365) == iso(365)
        assert resolver().cutoff(366) == iso(365)
        assert resolver().cutoff(100000) == iso(365)

    def test_the_retention_period_is_a_year(self):
        assert Settings().retention_days == 365


class TestResolveWindow:
    def test_a_day_count_gives_a_rolling_window_ending_today(self):
        w = resolve(90)
        assert w == TimeWindow(start=iso(90), end=FROZEN_TODAY, period=None, days=90, label="Last 90 days")

    def test_the_default_is_thirty_days(self):
        assert resolve().days == 30
        assert resolve(None).days == 30
        assert resolve(0).days == 30          # zero is no choice at all

    def test_a_period_gives_its_own_nineteenth_to_eighteenth_range(self):
        w = resolve(period="2026-08")
        assert w == TimeWindow(start="2026-08-19", end="2026-09-18", period="2026-08", days=None,
                               label="19 Aug – 18 Sep 2026")

    def test_a_period_wins_when_both_are_given(self):
        w = resolve(7, "2026-08")
        assert w.period == "2026-08" and w.days is None and w.start == "2026-08-19"

    def test_an_empty_period_means_the_day_count(self):
        assert resolve(7, "").days == 7
        assert resolve(7, None).period is None

    def test_a_bad_period_raises_a_value_error(self):
        with pytest.raises(ValueError):
            resolve(30, "garbage")

    def test_a_window_longer_than_the_retention_period_is_cut_to_a_year_but_keeps_the_requested_count(self):
        w = resolve(1000)
        assert w.start == iso(365)
        assert w.days == 1000 and w.label == "Last 1000 days"

    def test_period_windows_ignore_the_retention_cap(self):
        assert resolve(period="2024-01").start == "2024-01-19"

    def test_the_end_of_a_rolling_window_is_today(self):
        w = resolve(30, on="2027-03-01")
        assert (w.end, w.start) == ("2027-03-01", "2027-01-30")




class TestWindowPayload:
    def test_a_rolling_window_reports_its_day_count(self):
        assert resolve(90).to_payload() == {"windowDays": 90, "period": None, "windowLabel": "Last 90 days"}

    def test_a_period_window_reports_the_period_and_no_day_count(self):
        assert resolve(period="2026-08").to_payload() == {
            "windowDays": None, "period": "2026-08", "windowLabel": "19 Aug – 18 Sep 2026"}

    def test_the_period_key_is_echoed_back_as_the_caller_wrote_it(self):
        w = resolve(period="2026-8")
        assert (w.period, w.start) == ("2026-8", "2026-08-19")

    def test_a_shorter_retention_period_caps_the_window(self):
        r = WindowResolver(FixedClock(FROZEN_TODAY), retention_days=30)
        assert r.resolve(90).start == iso(30)
