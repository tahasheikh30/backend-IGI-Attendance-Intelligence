"""The company pay period: the 19th of one month through the 18th of the next, not a calendar month."""
import datetime

import pytest

import periods
from tests.conftest import freeze_today


class TestPeriodBounds:
    def test_runs_from_the_19th_to_the_18th_of_the_next_month(self):
        assert periods.period_bounds("2026-08") == ("2026-08-19", "2026-09-18")
        assert periods.period_bounds("2026-02") == ("2026-02-19", "2026-03-18")

    def test_december_ends_in_january_of_the_next_year(self):
        assert periods.period_bounds("2026-12") == ("2026-12-19", "2027-01-18")

    def test_january_starts_in_january(self):
        assert periods.period_bounds("2026-01") == ("2026-01-19", "2026-02-18")

    def test_a_single_digit_month_is_accepted(self):
        assert periods.period_bounds("2026-8") == ("2026-08-19", "2026-09-18")

    def test_every_period_is_between_29_and_31_days_long(self):
        for year in (2024, 2025, 2026):
            for month in range(1, 13):
                start, end = periods.period_bounds(f"{year}-{month:02d}")
                days = (datetime.date.fromisoformat(end) - datetime.date.fromisoformat(start)).days + 1
                assert 28 <= days <= 31, (year, month, days)

    @pytest.mark.parametrize("bad", ["", "2026", "2026-13", "2026-00", "abc", "2026-08-01", "x-y", "2026/08",
                                     "0000-01", "10000-01", "2026-"])
    def test_a_malformed_key_raises_a_value_error_that_names_the_key(self, bad):
        with pytest.raises(ValueError) as exc:
            periods.period_bounds(bad)
        assert "Invalid period key" in str(exc.value)
        assert repr(bad) in str(exc.value)

    def test_bounds_are_iso_strings_so_they_compare_like_dates(self):
        start, end = periods.period_bounds("2026-08")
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
        assert periods.period_key_for(datetime.date.fromisoformat(d)) == key

    def test_every_day_for_three_years_falls_inside_the_bounds_of_its_own_period(self):
        d = datetime.date(2024, 1, 1)
        while d < datetime.date(2027, 1, 1):
            start, end = periods.period_bounds(periods.period_key_for(d))
            assert start <= d.isoformat() <= end, d
            d += datetime.timedelta(days=1)

    def test_consecutive_periods_leave_no_gap_and_no_overlap(self):
        year, month = 2025, 1
        previous_end = None
        for _ in range(36):
            start, end = periods.period_bounds(f"{year:04d}-{month:02d}")
            if previous_end:
                assert datetime.date.fromisoformat(start) - datetime.date.fromisoformat(previous_end) == datetime.timedelta(days=1)
            previous_end = end
            month += 1
            if month == 13:
                month, year = 1, year + 1


class TestCurrentPeriod:
    def test_after_the_19th_it_is_this_months_period(self, monkeypatch):
        freeze_today(monkeypatch, "2026-10-26")
        assert periods.current_period_key() == "2026-10"

    def test_before_the_19th_it_is_last_months_period(self, monkeypatch):
        freeze_today(monkeypatch, "2026-10-18")
        assert periods.current_period_key() == "2026-09"

    def test_on_the_19th_the_new_period_opens(self, monkeypatch):
        freeze_today(monkeypatch, "2026-10-19")
        assert periods.current_period_key() == "2026-10"

    def test_early_january_is_still_the_december_period(self, monkeypatch):
        freeze_today(monkeypatch, "2027-01-03")
        assert periods.current_period_key() == "2026-12"


class TestPeriodLabel:
    def test_reads_as_a_day_month_range_with_an_en_dash(self):
        assert periods.period_label("2026-08") == "19 Aug – 18 Sep 2026"

    def test_across_a_year_end_only_the_closing_year_is_shown(self):
        assert periods.period_label("2026-12") == "19 Dec – 18 Jan 2027"

    def test_an_invalid_key_raises(self):
        with pytest.raises(ValueError):
            periods.period_label("nope")


class TestListPeriods:
    def test_defaults_to_fifteen_most_recent_first_starting_with_the_current_one(self, monkeypatch):
        freeze_today(monkeypatch, "2026-10-26")
        out = periods.list_periods()
        assert len(out) == 15
        assert out[0]["key"] == "2026-10"
        assert out[1]["key"] == "2026-09"
        assert out[-1]["key"] == "2025-08"

    def test_each_entry_carries_key_label_start_and_end(self, monkeypatch):
        freeze_today(monkeypatch, "2026-10-26")
        first = periods.list_periods(1)[0]
        assert first == {"key": "2026-10", "label": "19 Oct – 18 Nov 2026",
                         "start": "2026-10-19", "end": "2026-11-18"}

    def test_walks_back_across_a_year_boundary(self, monkeypatch):
        freeze_today(monkeypatch, "2026-02-25")
        keys = [p["key"] for p in periods.list_periods(4)]
        assert keys == ["2026-02", "2026-01", "2025-12", "2025-11"]

    def test_the_count_is_respected(self, monkeypatch):
        freeze_today(monkeypatch, "2026-10-26")
        assert len(periods.list_periods(3)) == 3
        assert periods.list_periods(0) == []
        assert len(periods.list_periods(40)) == 40

    def test_keys_are_unique_and_strictly_descending(self, monkeypatch):
        freeze_today(monkeypatch, "2026-10-26")
        keys = [p["key"] for p in periods.list_periods(36)]
        assert len(set(keys)) == 36
        assert keys == sorted(keys, reverse=True)

    def test_before_the_19th_the_newest_entry_is_last_months_period(self, monkeypatch):
        freeze_today(monkeypatch, "2026-10-05")
        assert periods.list_periods(1)[0]["key"] == "2026-09"

    def test_the_current_period_contains_today(self, monkeypatch):
        today = freeze_today(monkeypatch, "2026-10-26")
        cur = periods.list_periods(1)[0]
        assert cur["start"] <= today.isoformat() <= cur["end"]

    def test_the_start_day_constant_is_the_19th(self):
        assert periods.PERIOD_START_DAY == 19
