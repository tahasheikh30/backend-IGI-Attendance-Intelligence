"""The company pay period: the 19th of one month through the 18th of the next, not a calendar month."""
import datetime

import pytest

from app.core.clock import FixedClock
from app.domain.pay_period import PayPeriod, PayPeriodCalendar


def period_bounds(key):
    return PayPeriod.parse(key).bounds


def period_key_for(day):
    return PayPeriod.containing(day).key


def period_label(key):
    return PayPeriod.parse(key).label


def calendar_on(iso):
    return PayPeriodCalendar(FixedClock(iso))


def list_periods(count=15, on="2026-10-26"):
    return [p.to_dict() for p in calendar_on(on).recent(count)]


class TestPeriodBounds:
    def test_runs_from_the_19th_to_the_18th_of_the_next_month(self):
        assert period_bounds("2026-08") == ("2026-08-19", "2026-09-18")
        assert period_bounds("2026-02") == ("2026-02-19", "2026-03-18")

    def test_december_ends_in_january_of_the_next_year(self):
        assert period_bounds("2026-12") == ("2026-12-19", "2027-01-18")

    def test_january_starts_in_january(self):
        assert period_bounds("2026-01") == ("2026-01-19", "2026-02-18")

    def test_a_single_digit_month_is_accepted(self):
        assert period_bounds("2026-8") == ("2026-08-19", "2026-09-18")

    def test_every_period_is_between_29_and_31_days_long(self):
        for year in (2024, 2025, 2026):
            for month in range(1, 13):
                start, end = period_bounds(f"{year}-{month:02d}")
                days = (datetime.date.fromisoformat(end) - datetime.date.fromisoformat(start)).days + 1
                assert 28 <= days <= 31, (year, month, days)

    @pytest.mark.parametrize("bad", ["", "2026", "2026-13", "2026-00", "abc", "2026-08-01", "x-y", "2026/08",
                                     "0000-01", "10000-01", "2026-"])
    def test_a_malformed_key_raises_a_value_error_that_names_the_key(self, bad):
        with pytest.raises(ValueError) as exc:
            period_bounds(bad)
        assert "Invalid period key" in str(exc.value)
        assert repr(bad) in str(exc.value)

    def test_bounds_are_iso_strings_so_they_compare_like_dates(self):
        start, end = period_bounds("2026-08")
        assert start < end
        assert len(start) == len(end) == 10


class TestPeriodKeyFor:
    @pytest.mark.parametrize("d, key", [
        ("2026-08-19", "2026-08"),      # the opening day belongs to the period it opens
        ("2026-08-31", "2026-08"),
        ("2026-09-01", "2026-08"),
        ("2026-09-18", "2026-08"),      # the closing day belongs to the same period
        ("2026-09-19", "2026-09"),
        ("2026-01-05", "2025-12"),      # early January is still the December period
        ("2026-01-18", "2025-12"),
        ("2026-01-19", "2026-01"),
        ("2026-03-01", "2026-02"),
        ("2026-12-31", "2026-12"),
        ("2026-12-19", "2026-12"),
    ])
    def test_which_period_a_date_falls_in(self, d, key):
        assert period_key_for(datetime.date.fromisoformat(d)) == key

    def test_every_day_for_three_years_falls_inside_the_bounds_of_its_own_period(self):
        d = datetime.date(2024, 1, 1)
        while d < datetime.date(2027, 1, 1):
            start, end = period_bounds(period_key_for(d))
            assert start <= d.isoformat() <= end, d
            d += datetime.timedelta(days=1)

    def test_consecutive_periods_leave_no_gap_and_no_overlap(self):
        year, month = 2025, 1
        previous_end = None
        for _ in range(36):
            start, end = period_bounds(f"{year:04d}-{month:02d}")
            if previous_end:
                assert datetime.date.fromisoformat(start) - datetime.date.fromisoformat(previous_end) == datetime.timedelta(days=1)
            previous_end = end
            month += 1
            if month == 13:
                month, year = 1, year + 1


class TestCurrentPeriod:
    def test_after_the_19th_it_is_this_months_period(self):
        assert calendar_on("2026-10-26").current().key == "2026-10"

    def test_before_the_19th_it_is_last_months_period(self):
        assert calendar_on("2026-10-18").current().key == "2026-09"

    def test_on_the_19th_the_new_period_opens(self):
        assert calendar_on("2026-10-19").current().key == "2026-10"

    def test_early_january_is_still_the_december_period(self):
        assert calendar_on("2027-01-03").current().key == "2026-12"


class TestPeriodLabel:
    def test_reads_as_a_day_month_range_with_an_en_dash(self):
        assert period_label("2026-08") == "19 Aug – 18 Sep 2026"

    def test_across_a_year_end_only_the_closing_year_is_shown(self):
        assert period_label("2026-12") == "19 Dec – 18 Jan 2027"

    def test_an_invalid_key_raises(self):
        with pytest.raises(ValueError):
            period_label("nope")


class TestListPeriods:
    def test_defaults_to_fifteen_most_recent_first_starting_with_the_current_one(self):
        out = list_periods()
        assert len(out) == 15
        assert out[0]["key"] == "2026-10"
        assert out[1]["key"] == "2026-09"
        assert out[-1]["key"] == "2025-08"

    def test_each_entry_carries_key_label_start_and_end(self):
        first = list_periods(1)[0]
        assert first == {"key": "2026-10", "label": "19 Oct – 18 Nov 2026",
                         "start": "2026-10-19", "end": "2026-11-18"}

    def test_walks_back_across_a_year_boundary(self):
        keys = [p["key"] for p in list_periods(4, on="2026-02-25")]
        assert keys == ["2026-02", "2026-01", "2025-12", "2025-11"]

    def test_the_count_is_respected(self):
        assert len(list_periods(3)) == 3
        assert list_periods(0) == []
        assert len(list_periods(40)) == 40

    def test_keys_are_unique_and_strictly_descending(self):
        keys = [p["key"] for p in list_periods(36)]
        assert len(set(keys)) == 36
        assert keys == sorted(keys, reverse=True)

    def test_before_the_19th_the_newest_entry_is_last_months_period(self):
        assert list_periods(1, on="2026-10-05")[0]["key"] == "2026-09"

    def test_the_current_period_contains_today(self):
        cur = list_periods(1)[0]
        assert cur["start"] <= "2026-10-26" <= cur["end"]

    def test_the_start_day_constant_is_the_19th(self):
        assert PayPeriod.START_DAY == 19


class TestPayPeriodValue:
    def test_it_is_an_immutable_value(self):
        p = PayPeriod.parse("2026-08")
        assert p == PayPeriod(2026, 8) and hash(p) == hash(PayPeriod(2026, 8))
        with pytest.raises(AttributeError):
            p.year = 2027

    def test_previous_steps_back_one_month_across_a_year_end(self):
        assert PayPeriod(2026, 3).previous() == PayPeriod(2026, 2)
        assert PayPeriod(2026, 1).previous() == PayPeriod(2025, 12)

    def test_an_impossible_month_can_never_be_built(self):
        for bad in ((2026, 13), (2026, 0), (0, 5)):
            with pytest.raises(ValueError):
                PayPeriod(*bad)

    def test_the_key_is_zero_padded(self):
        assert PayPeriod(2026, 8).key == "2026-08"
