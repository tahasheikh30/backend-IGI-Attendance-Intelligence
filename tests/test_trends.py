"""
The analytics page charts, regrouped from per-day totals. These tests feed AttendanceTrends hand-made rows,
so every expected number can be checked by eye; test_api_views.py checks the same charts end to end.
"""
import pytest

from app.domain.trends import LATE_BUCKETS, WEEKDAY_ORDER, AttendanceTrends


def day(date, name, scheduled=10, late=0, early=0, missing=0, ot=0, buckets=(0, 0, 0, 0, 0)):
    row = {"date": date, "day_name": name, "scheduled": scheduled, "late": late, "early": early,
           "missing": missing, "ot_min_total": ot}
    row.update({f"late_bucket_{i}": n for i, n in enumerate(buckets)})
    return row


# 2026-08-17 is a Monday.
WEEK_1 = [day("2026-08-17", "Monday", 10, 2, 1, 0, 60, (1, 1, 0, 0, 0)),
          day("2026-08-18", "Tuesday", 10, 4, 0, 1, 0, (0, 2, 2, 0, 0)),
          day("2026-08-23", "Sunday", 2, 0, 0, 0, 0)]
WEEK_2 = [day("2026-08-24", "Monday", 10, 5, 2, 0, 120, (0, 0, 3, 1, 1))]


class TestWeekly:
    def test_iso_weeks_group_monday_to_sunday_and_report_their_first_day(self):
        out = AttendanceTrends(WEEK_1 + WEEK_2).weekly()
        assert [w["week"] for w in out] == ["2026-08-17", "2026-08-24"]
        assert out[0] == {"week": "2026-08-17", "latePct": round(100 * 6 / 22, 1), "earlyPct": round(100 * 1 / 22, 1),
                          "missing": 1, "otHours": 1.0}
        assert out[1]["latePct"] == 50.0 and out[1]["otHours"] == 2.0

    def test_pay_period_weeks_are_seven_day_chunks_from_the_anchor(self):
        rows = [day("2026-08-19", "Wednesday", 10, 1), day("2026-08-25", "Tuesday", 10, 2),
                day("2026-08-26", "Wednesday", 10, 3)]
        out = AttendanceTrends(rows).weekly(period_anchor="2026-08-19")
        assert [w["week"] for w in out] == ["2026-08-19", "2026-08-26"]
        assert [w["latePct"] for w in out] == [15.0, 30.0]

    def test_the_same_days_group_differently_with_and_without_the_anchor(self):
        rows = [day("2026-08-19", "Wednesday"), day("2026-08-24", "Monday")]
        assert len(AttendanceTrends(rows).weekly()) == 2             # two calendar weeks
        assert len(AttendanceTrends(rows).weekly(period_anchor="2026-08-19")) == 1   # one 7 day chunk

    def test_a_week_across_a_year_end_is_one_iso_week(self):
        rows = [day("2026-12-30", "Wednesday"), day("2027-01-01", "Friday")]
        out = AttendanceTrends(rows).weekly()
        assert len(out) == 1 and out[0]["week"] == "2026-12-30"

    def test_rows_for_the_same_date_with_different_weekday_labels_still_add_up(self):
        rows = [day("2026-08-17", "Monday", 5, 1), day("2026-08-17", None, 5, 1)]
        assert AttendanceTrends(rows).weekly()[0]["latePct"] == 20.0

    def test_nothing_in_nothing_out(self):
        assert AttendanceTrends([]).weekly() == []

    def test_a_week_with_nothing_scheduled_has_zero_rates_not_an_error(self):
        out = AttendanceTrends([day("2026-08-17", "Monday", 0, 0)]).weekly()
        assert out[0]["latePct"] == 0.0 and out[0]["earlyPct"] == 0.0

    def test_null_counts_are_treated_as_zero(self):
        row = day("2026-08-17", "Monday")
        row.update(late=None, early=None, missing=None, ot_min_total=None)
        assert AttendanceTrends([row]).weekly()[0]["otHours"] == 0.0


class TestDayOfWeek:
    def test_always_seven_entries_monday_first(self):
        out = AttendanceTrends([]).day_of_week()
        assert [d["day"] for d in out] == WEEKDAY_ORDER and [d["shortDay"] for d in out][:2] == ["Mon", "Tue"]
        assert all(d["latePct"] == 0 and d["earlyPct"] == 0 and d["scheduled"] == 0 for d in out)

    def test_the_same_weekday_on_different_dates_is_added_together(self):
        out = {d["day"]: d for d in AttendanceTrends(WEEK_1 + WEEK_2).day_of_week()}
        assert out["Monday"]["scheduled"] == 20
        assert out["Monday"]["latePct"] == 35.0 and out["Monday"]["earlyPct"] == 15.0

    def test_the_sample_size_travels_with_the_percentage(self):
        sunday = {d["day"]: d for d in AttendanceTrends(WEEK_1).day_of_week()}["Sunday"]
        assert sunday["scheduled"] == 2 and sunday["latePct"] == 0.0

    def test_rows_without_a_weekday_name_are_left_out_of_this_chart(self):
        out = AttendanceTrends([day("2026-08-17", None, 10, 5)]).day_of_week()
        assert sum(d["scheduled"] for d in out) == 0


class TestLateDistribution:
    def test_the_bands_are_the_documented_ones(self):
        assert [label for _, _, label in LATE_BUCKETS] == ["0-15m", "15-30m", "30-60m", "1-2h", "2h+"]

    def test_counts_are_summed_across_days(self):
        out = AttendanceTrends(WEEK_1 + WEEK_2).late_distribution()
        assert out == [{"bucket": "0-15m", "count": 1}, {"bucket": "15-30m", "count": 3},
                       {"bucket": "30-60m", "count": 5}, {"bucket": "1-2h", "count": 1}, {"bucket": "2h+", "count": 1}]

    def test_always_five_bands_even_with_no_data(self):
        out = AttendanceTrends([]).late_distribution()
        assert len(out) == 5 and all(b["count"] == 0 for b in out)


class TestDailyHeatmap:
    def test_one_entry_per_date_oldest_first(self):
        out = AttendanceTrends(list(reversed(WEEK_1 + WEEK_2))).daily_heatmap()
        assert [d["date"] for d in out] == ["2026-08-17", "2026-08-18", "2026-08-23", "2026-08-24"]
        assert out[0] == {"date": "2026-08-17", "latePct": 20.0, "scheduled": 10}

    def test_a_day_with_nobody_scheduled_has_a_zero_rate(self):
        assert AttendanceTrends([day("2026-08-23", "Sunday", 0, 0)]).daily_heatmap()[0]["latePct"] == 0
