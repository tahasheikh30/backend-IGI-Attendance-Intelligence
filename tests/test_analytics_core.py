"""
The aggregation shared by the dashboard and the PDF reports: the date window, the per employee numbers, the
weekly hours, and the anomaly score. "Today" is frozen at 2026-10-26 (a Monday).
"""
import datetime

import pytest

import analytics_core as ac
from tests import fixtures as fx
from tests.conftest import FROZEN_TODAY, freeze_today

TODAY = datetime.date.fromisoformat(FROZEN_TODAY)


def iso(offset):
    return (TODAY - datetime.timedelta(days=offset)).isoformat()


def by_emp(rows):
    return {r["empNo"]: r for r in rows}


class TestCutoff:
    def test_is_that_many_days_before_today(self, today):
        assert ac.cutoff(30) == iso(30)
        assert ac.cutoff(1) == iso(1)
        assert ac.cutoff(0) == iso(0)

    def test_is_capped_at_the_retention_period(self, today):
        assert ac.cutoff(365) == iso(365)
        assert ac.cutoff(366) == iso(365)
        assert ac.cutoff(100000) == iso(365)

    def test_the_retention_period_is_a_year(self):
        assert ac.RETENTION_DAYS == 365


class TestResolveWindow:
    def test_a_day_count_gives_a_rolling_window_ending_today(self, today):
        w = ac.resolve_window(90)
        assert w == {"start": iso(90), "end": FROZEN_TODAY, "period": None, "days": 90, "label": "Last 90 days"}

    def test_the_default_is_thirty_days(self, today):
        assert ac.resolve_window()["days"] == 30
        assert ac.resolve_window(None)["days"] == 30
        assert ac.resolve_window(0)["days"] == 30          # zero is no choice at all

    def test_a_period_gives_its_own_nineteenth_to_eighteenth_range(self, today):
        w = ac.resolve_window(period="2026-08")
        assert w == {"start": "2026-08-19", "end": "2026-09-18", "period": "2026-08", "days": None,
                     "label": "19 Aug – 18 Sep 2026"}

    def test_a_period_wins_when_both_are_given(self, today):
        w = ac.resolve_window(7, "2026-08")
        assert w["period"] == "2026-08" and w["days"] is None and w["start"] == "2026-08-19"

    def test_an_empty_period_means_the_day_count(self, today):
        assert ac.resolve_window(7, "")["days"] == 7
        assert ac.resolve_window(7, None)["period"] is None

    def test_a_bad_period_raises_a_value_error(self, today):
        with pytest.raises(ValueError):
            ac.resolve_window(30, "garbage")

    def test_a_window_longer_than_the_retention_period_is_cut_to_a_year_but_keeps_the_requested_count(self, today):
        w = ac.resolve_window(1000)
        assert w["start"] == iso(365)
        assert w["days"] == 1000 and w["label"] == "Last 1000 days"

    def test_period_windows_ignore_the_retention_cap(self, today):
        assert ac.resolve_window(period="2024-01")["start"] == "2024-01-19"

    def test_the_end_of_a_rolling_window_is_today(self, monkeypatch):
        freeze_today(monkeypatch, "2027-03-01")
        w = ac.resolve_window(30)
        assert w["end"] == "2027-03-01" and w["start"] == "2027-01-30"


class TestEmployeeRows:
    def window(self):
        return iso(10), iso(1)

    def test_aggregates_the_days_of_each_employee(self, dataset, storage):
        rows = by_emp(ac.employee_rows(*self.window()))
        g1 = rows["G1"]
        assert g1["name"] == "Ali Khan" and g1["dept"] == "Finance" and g1["company"] == "IGI General"
        assert g1["grade"] == "G1"
        assert (g1["scheduled"], g1["late"], g1["latePct"]) == (10, 5, 50.0)
        assert (g1["early"], g1["earlyPct"]) == (2, 20.0)
        assert g1["missing"] == 1
        assert (g1["otHours"], g1["otDays"], g1["otPct"]) == (2.0, 2, 20.0)
        assert g1["avgLateMin"] == 20.0
        assert g1["shortShift"] == 2 and g1["lateWithOt"] == 1

    def test_an_employee_who_was_never_late_has_zeros(self, dataset, storage):
        g2 = by_emp(ac.employee_rows(*self.window()))["G2"]
        assert (g2["scheduled"], g2["late"], g2["latePct"], g2["early"], g2["missing"]) == (10, 0, 0.0, 0, 0)
        assert (g2["otHours"], g2["otDays"], g2["avgLateMin"], g2["shortShift"], g2["lateWithOt"]) == (0.0, 0, 0.0, 0, 0)

    def test_the_average_late_minutes_only_counts_late_days(self, dataset, storage):
        rows = by_emp(ac.employee_rows(*self.window()))
        assert rows["G3"]["avgLateMin"] == 10.0        # two late days of 10, eight on time days that do not dilute it
        assert rows["L1"]["avgLateMin"] == 30.0

    def test_rest_days_are_not_scheduled_days(self, dataset, storage):
        l2 = by_emp(ac.employee_rows(*self.window()))["L2"]
        assert l2["scheduled"] == 5          # five days at work and three rest days
        assert l2["latePct"] == 0.0

    def test_holidays_are_not_scheduled_days_but_leave_and_missing_punches_are(self, storage):
        fx.add_employee(storage, "X", "Xavier", "IT")
        for off, code in ((1, "H"), (2, "V"), (3, "M"), (4, "P"), (5, "R")):
            fx.add_day(storage, "X", iso(off), code)
        x = ac.employee_rows(iso(10), iso(1))[0]
        assert x["scheduled"] == 3 and x["missing"] == 1

    def test_an_early_leave_is_counted_even_on_a_day_that_was_coded_late(self, dataset, storage):
        # G1 left early on two days that were coded L (late wins the code): they must still count as early
        g1 = by_emp(ac.employee_rows(*self.window()))["G1"]
        assert g1["early"] == 2

    def test_percentages_are_rounded_to_one_decimal(self, storage):
        fx.add_employee(storage, "X", "Xavier", "IT")
        for off in range(1, 4):
            fx.add_day(storage, "X", iso(off), "L" if off == 1 else "P", late=10 if off == 1 else 0)
        assert ac.employee_rows(iso(5), iso(1))[0]["latePct"] == 33.3

    def test_overtime_hours_are_rounded_to_one_decimal(self, storage):
        fx.add_employee(storage, "X", "Xavier", "IT")
        fx.add_day(storage, "X", iso(1), "P", ot=50)
        assert ac.employee_rows(iso(5), iso(1))[0]["otHours"] == 0.8

    def test_an_employee_with_only_rest_days_has_zero_percentages_not_an_error(self, storage):
        fx.add_employee(storage, "X", "Xavier", "IT")
        fx.add_day(storage, "X", iso(1), "R")
        x = ac.employee_rows(iso(5), iso(1))[0]
        assert x["scheduled"] == 0 and x["latePct"] == 0.0 and x["earlyPct"] == 0.0 and x["otPct"] == 0.0

    def test_the_average_late_minutes_is_a_float(self, dataset, storage):
        for r in ac.employee_rows(*self.window()):
            assert isinstance(r["avgLateMin"], float)

    def test_every_row_has_every_field_the_api_and_reports_read(self, dataset, storage):
        expected = {"empNo", "name", "dept", "grade", "company", "scheduled", "late", "latePct", "early", "earlyPct",
                    "missing", "otHours", "otDays", "otPct", "avgLateMin", "shortShift", "lateWithOt"}
        for r in ac.employee_rows(*self.window()):
            assert set(r) == expected


class TestEmployeeRowsWindow:
    def test_both_ends_of_the_range_are_included(self, storage):
        fx.add_employee(storage, "X", "Xavier", "IT")
        for off in (0, 1, 2, 3):
            fx.add_day(storage, "X", iso(off), "P")
        assert ac.employee_rows(iso(2), iso(1))[0]["scheduled"] == 2
        assert ac.employee_rows(iso(3), iso(0))[0]["scheduled"] == 4

    def test_days_outside_the_range_are_ignored(self, dataset, storage):
        rows = ac.employee_rows(iso(3), iso(1))
        assert by_emp(rows)["G2"]["scheduled"] == 3

    def test_an_employee_with_no_days_in_the_range_is_not_listed(self, dataset, storage):
        assert ac.employee_rows(iso(60), iso(40)) == []

    def test_an_employee_with_no_attendance_at_all_is_never_listed(self, storage):
        fx.add_employee(storage, "X", "Xavier", "IT")
        assert ac.employee_rows(iso(30), iso(0)) == []

    def test_a_period_range_that_is_not_near_today_works(self, storage):
        fx.add_employee(storage, "X", "Xavier", "IT")
        fx.add_day(storage, "X", "2026-08-19", "P")
        fx.add_day(storage, "X", "2026-09-18", "L", late=10)
        fx.add_day(storage, "X", "2026-09-19", "L", late=10)       # the next period
        x = ac.employee_rows("2026-08-19", "2026-09-18")[0]
        assert x["scheduled"] == 2 and x["late"] == 1


class TestEmployeeRowsFilters:
    def ids(self, **kw):
        return sorted(r["empNo"] for r in ac.employee_rows(iso(10), iso(1), **kw))

    def test_no_filter_lists_everyone(self, dataset, storage):
        assert self.ids() == ["G1", "G2", "G3", "L1", "L2", "N1"]

    def test_a_department_pools_every_company_that_has_one_of_that_name(self, dataset, storage):
        assert self.ids(dept="Finance") == ["G1", "G2", "L1"]

    def test_a_department_in_one_company(self, dataset, storage):
        assert self.ids(dept="Finance", company="IGI General") == ["G1", "G2"]
        assert self.ids(dept="Finance", company="IGI Life") == ["L1"]

    def test_a_company_alone(self, dataset, storage):
        assert self.ids(company="IGI General") == ["G1", "G2", "G3"]

    def test_a_department_that_does_not_exist_in_that_company_is_empty(self, dataset, storage):
        assert self.ids(dept="HR", company="IGI General") == []
        assert self.ids(dept="Nope") == []
        assert self.ids(company="Nope") == []

    def test_a_department_scope_is_an_exact_company_and_department_pair(self, dataset, storage):
        assert self.ids(dept_scope=[("IGI General", "Finance")]) == ["G1", "G2"]
        assert self.ids(dept_scope=[("IGI Life", "Finance")]) == ["L1"]

    def test_a_department_scope_may_list_several_pairs(self, dataset, storage):
        assert self.ids(dept_scope=[("IGI General", "IT"), ("IGI Life", "HR")]) == ["G3", "L2"]

    def test_a_department_scope_never_widens_to_the_same_name_in_another_company(self, dataset, storage):
        assert "L1" not in self.ids(dept_scope=[("IGI General", "Finance")])

    def test_an_empty_department_scope_returns_nothing_rather_than_everything(self, dataset, storage):
        assert self.ids(dept_scope=[]) == []

    def test_a_company_scope_covers_every_department_in_the_company(self, dataset, storage):
        assert self.ids(company_scope=["IGI Life"]) == ["L1", "L2"]
        assert self.ids(company_scope=["IGI General", "IGI Life"]) == ["G1", "G2", "G3", "L1", "L2"]

    def test_an_empty_company_scope_returns_nothing_rather_than_everything(self, dataset, storage):
        assert self.ids(company_scope=[]) == []

    def test_a_scope_overrides_the_plain_filters(self, dataset, storage):
        assert self.ids(dept="HR", company="IGI Life", dept_scope=[("IGI General", "IT")]) == ["G3"]
        assert self.ids(dept="HR", company_scope=["IGI General"]) == ["G1", "G2", "G3"]

    def test_a_company_scope_reaches_a_department_added_later(self, dataset, storage):
        fx.add_employee(storage, "L9", "Late Joiner", "Brand New Dept", company="IGI Life")
        fx.add_day(storage, "L9", iso(1), "P")
        assert "L9" in self.ids(company_scope=["IGI Life"])

    def test_an_employee_without_a_company_is_in_the_unfiltered_view_only(self, dataset, storage):
        assert "N1" in self.ids()
        assert "N1" not in self.ids(company="IGI General")
        assert "N1" not in self.ids(company_scope=["IGI General", "IGI Life"])

    def test_sql_in_a_filter_value_is_just_text(self, dataset, storage):
        assert self.ids(dept="Finance'; DROP TABLE employees; --") == []
        assert self.ids(company="' OR '1'='1") == []
        assert self.ids(dept_scope=[("x' OR '1'='1", "y")]) == []
        assert self.ids() == ["G1", "G2", "G3", "L1", "L2", "N1"]


class TestWeeklyHours:
    def seed(self, storage, rows):
        fx.add_employee(storage, "W", "Wasim", "IT")
        for date, code, tin, tout in rows:
            fx.add_day(storage, "W", date, code, time_in=tin, time_out=tout)

    ISO_WEEK_ROWS = [
        ("2026-08-17", "P", "09:00:00", "17:30:00"), ("2026-08-18", "P", "09:00:00", "17:30:00"),
        ("2026-08-19", "P", "09:00:00", "17:30:00"), ("2026-08-20", "P", "09:00:00", "17:30:00"),
        ("2026-08-21", "P", "09:00:00", "17:30:00"),
        ("2026-08-24", "L", "09:30:00", "18:30:00"), ("2026-08-25", "E", "09:00:00", "18:00:00"),
    ]

    def test_totals_the_hours_between_clock_in_and_clock_out_by_iso_week(self, storage):
        self.seed(storage, self.ISO_WEEK_ROWS)
        weeks = ac.employee_weekly_hours("W", "2026-08-10", "2026-08-31")
        assert weeks == [
            {"weekStart": "2026-08-17", "weekEnd": "2026-08-21", "daysPresent": 5, "totalHours": 42.5, "avgHoursPerDay": 8.5},
            {"weekStart": "2026-08-24", "weekEnd": "2026-08-25", "daysPresent": 2, "totalHours": 18.0, "avgHoursPerDay": 9.0},
        ]

    def test_weeks_come_oldest_first(self, storage):
        self.seed(storage, self.ISO_WEEK_ROWS)
        starts = [w["weekStart"] for w in ac.employee_weekly_hours("W", "2026-08-01", "2026-08-31")]
        assert starts == sorted(starts)

    def test_rest_days_holidays_leave_and_missing_punches_are_not_counted(self, storage):
        self.seed(storage, [("2026-08-17", "P", "09:00:00", "17:00:00"), ("2026-08-18", "R", "09:00:00", "17:00:00"),
                            ("2026-08-19", "H", "09:00:00", "17:00:00"), ("2026-08-20", "V", "09:00:00", "17:00:00"),
                            ("2026-08-21", "M", "09:00:00", "17:00:00")])
        (week,) = ac.employee_weekly_hours("W", "2026-08-10", "2026-08-31")
        assert week["daysPresent"] == 1 and week["totalHours"] == 8.0

    def test_a_day_with_only_one_punch_is_not_counted(self, storage):
        self.seed(storage, [("2026-08-17", "P", "09:00:00", "17:00:00"), ("2026-08-18", "P", "09:00:00", None),
                            ("2026-08-19", "P", None, "17:00:00")])
        (week,) = ac.employee_weekly_hours("W", "2026-08-10", "2026-08-31")
        assert week["daysPresent"] == 1

    def test_seconds_count_and_the_total_is_rounded_to_one_decimal(self, storage):
        self.seed(storage, [("2026-08-17", "P", "09:00:00", "17:20:00")])      # 8h20m = 8.333...
        (week,) = ac.employee_weekly_hours("W", "2026-08-10", "2026-08-31")
        assert week["totalHours"] == 8.3 and week["avgHoursPerDay"] == 8.3

    def test_only_the_requested_employee_and_range_are_included(self, storage):
        self.seed(storage, self.ISO_WEEK_ROWS)
        fx.add_employee(storage, "Z", "Zara", "IT")
        fx.add_day(storage, "Z", "2026-08-17", "P")
        weeks = ac.employee_weekly_hours("W", "2026-08-24", "2026-08-24")
        assert len(weeks) == 1 and weeks[0]["daysPresent"] == 1 and weeks[0]["totalHours"] == 9.0

    def test_no_clocked_days_gives_an_empty_list(self, storage):
        fx.add_employee(storage, "W", "Wasim", "IT")
        assert ac.employee_weekly_hours("W", "2026-08-01", "2026-08-31") == []
        assert ac.employee_weekly_hours("nobody", "2026-08-01", "2026-08-31") == []

    def test_a_pay_period_anchor_groups_into_seven_day_chunks_from_the_nineteenth(self, storage):
        rows = [("2026-08-19", "P", "09:00:00", "17:00:00"), ("2026-08-20", "P", "09:00:00", "17:00:00"),
                ("2026-08-24", "P", "09:00:00", "17:00:00"), ("2026-08-25", "P", "09:00:00", "17:00:00"),
                ("2026-08-26", "P", "09:00:00", "17:00:00"), ("2026-09-01", "P", "09:00:00", "17:00:00")]
        self.seed(storage, rows)
        chunks = ac.employee_weekly_hours("W", "2026-08-19", "2026-09-18", period_anchor="2026-08-19")
        assert [(c["weekStart"], c["weekEnd"], c["daysPresent"]) for c in chunks] == [
            ("2026-08-19", "2026-08-25", 4), ("2026-08-26", "2026-09-01", 2)]

    def test_without_the_anchor_the_same_days_fall_into_calendar_weeks(self, storage):
        rows = [("2026-08-19", "P", "09:00:00", "17:00:00"), ("2026-08-24", "P", "09:00:00", "17:00:00"),
                ("2026-08-26", "P", "09:00:00", "17:00:00"), ("2026-09-01", "P", "09:00:00", "17:00:00")]
        self.seed(storage, rows)
        weeks = ac.employee_weekly_hours("W", "2026-08-19", "2026-09-18")
        assert [(w["weekStart"], w["daysPresent"]) for w in weeks] == [
            ("2026-08-19", 1), ("2026-08-24", 2), ("2026-09-01", 1)]

    def test_a_week_that_crosses_a_year_end_is_one_iso_week(self, storage):
        self.seed(storage, [("2026-12-30", "P", "09:00:00", "17:00:00"), ("2026-12-31", "P", "09:00:00", "17:00:00"),
                            ("2027-01-01", "P", "09:00:00", "17:00:00")])
        (week,) = ac.employee_weekly_hours("W", "2026-12-28", "2027-01-03")
        assert week["daysPresent"] == 3 and week["weekStart"] == "2026-12-30" and week["weekEnd"] == "2027-01-01"


def emp(**kw):
    base = {"empNo": "x", "latePct": 0.0, "late": 0, "missing": 0, "shortShift": 0, "avgLateMin": 0.0, "scheduled": 10}
    base.update(kw)
    return base


class TestScoreAnomalies:
    def test_an_empty_list_comes_back_empty(self):
        assert ac.score_anomalies([]) == []

    def test_the_score_is_the_gap_to_the_group_average_plus_penalties(self):
        a = emp(empNo="a", latePct=60.0, late=6, avgLateMin=30.0)
        b = emp(empNo="b", latePct=0.0)
        out = ac.score_anomalies([b, a])
        assert [e["empNo"] for e in out] == ["a", "b"]
        assert by_emp(out)["a"]["anomalyScore"] == 33.0       # (60 - 30) + avgLateMin/10 because late > 5
        assert by_emp(out)["b"]["anomalyScore"] == -30.0

    def test_missing_punches_cost_ten_points_each_and_short_shifts_five(self):
        (e,) = ac.score_anomalies([emp(missing=2, shortShift=3)])
        assert e["anomalyScore"] == 35.0

    def test_the_average_late_minutes_only_count_after_more_than_five_late_days(self):
        (five,) = ac.score_anomalies([emp(late=5, avgLateMin=50.0)])
        (six,) = ac.score_anomalies([emp(late=6, avgLateMin=50.0)])
        assert five["anomalyScore"] == 0.0 and six["anomalyScore"] == 5.0

    def test_the_score_is_rounded_to_one_decimal(self):
        (e,) = ac.score_anomalies([emp(late=6, avgLateMin=12.34)])
        assert e["anomalyScore"] == 1.2

    def test_the_worst_score_comes_first(self):
        out = ac.score_anomalies([emp(empNo="ok"), emp(empNo="bad", missing=3), emp(empNo="worse", missing=5)])
        assert [e["empNo"] for e in out] == ["worse", "bad", "ok"]

    @pytest.mark.parametrize("pct, flagged", [(49.9, False), (50.0, True), (100.0, True)])
    def test_flagged_at_half_of_scheduled_days_late(self, pct, flagged):
        assert ac.score_anomalies([emp(latePct=pct)])[0]["flagged"] is flagged

    @pytest.mark.parametrize("missing, flagged", [(0, False), (3, False), (4, True), (9, True)])
    def test_flagged_at_four_missing_punches(self, missing, flagged):
        assert ac.score_anomalies([emp(missing=missing)])[0]["flagged"] is flagged

    @pytest.mark.parametrize("short, flagged", [(0, False), (2, False), (3, True), (8, True)])
    def test_flagged_at_three_short_shifts(self, short, flagged):
        assert ac.score_anomalies([emp(shortShift=short)])[0]["flagged"] is flagged

    @pytest.mark.parametrize("kw, punctual", [
        ({"scheduled": 5}, True),
        ({"scheduled": 4}, False),                    # too few days to earn the badge
        ({"scheduled": 30}, True),
        ({"scheduled": 10, "late": 1, "latePct": 10.0}, False),
        ({"scheduled": 10, "missing": 1}, False),
        ({"scheduled": 0}, False),
    ])
    def test_punctual_needs_five_scheduled_days_no_late_and_no_missing_punches(self, kw, punctual):
        assert ac.score_anomalies([emp(**kw)])[0]["punctual"] is punctual

    def test_a_person_cannot_be_both_flagged_and_punctual(self, dataset, storage):
        rows = ac.score_anomalies(ac.employee_rows(iso(10), iso(1)))
        for r in rows:
            assert not (r["flagged"] and r["punctual"])

    def test_the_seeded_company_is_classified_as_expected(self, dataset, storage):
        rows = by_emp(ac.score_anomalies(ac.employee_rows(iso(10), iso(1))))
        assert {k for k, r in rows.items() if r["flagged"]} == {"G1", "L1"}
        assert {k for k, r in rows.items() if r["punctual"]} == {"G2", "L2", "N1"}

    def test_the_dicts_are_scored_in_place_with_three_new_keys(self):
        e = emp()
        ac.score_anomalies([e])
        assert {"anomalyScore", "flagged", "punctual"} <= set(e)
