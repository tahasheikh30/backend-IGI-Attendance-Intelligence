"""
The attendance queries: per employee totals, who a scope lets through, and hours in the office per week.
"Today" is 2026-10-26 (a Monday); the dataset is described in tests/fixtures.py.
"""
import datetime

import pytest

from app.core.database import Database
from app.repositories.attendance import AttendanceRepository
from app.repositories.filters import EmployeeScope
from tests import fixtures as fx
from tests.conftest import FROZEN_TODAY

TODAY = datetime.date.fromisoformat(FROZEN_TODAY)
_DB: Database | None = None


@pytest.fixture(autouse=True)
def _bind(storage):
    """Make the freshly emptied database reachable from the helpers below."""
    global _DB
    _DB = storage


def iso(offset):
    return (TODAY - datetime.timedelta(days=offset)).isoformat()


def by_emp(rows):
    return {r["empNo"]: r for r in rows}


def employee_rows(start, end, dept=None, company=None, dept_scope=None, company_scope=None):
    scope = EmployeeScope.of(dept, company, dept_scope, company_scope)
    with _DB.connection() as conn:
        return AttendanceRepository(conn).employee_stats(start, end, scope)


def employee_weekly_hours(emp_no, start, end, period_anchor=None):
    with _DB.connection() as conn:
        return AttendanceRepository(conn).weekly_hours(emp_no, start, end, period_anchor)


class TestEmployeeRows:
    def window(self):
        return iso(10), iso(1)

    def test_aggregates_the_days_of_each_employee(self, dataset, storage):
        rows = by_emp(employee_rows(*self.window()))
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
        g2 = by_emp(employee_rows(*self.window()))["G2"]
        assert (g2["scheduled"], g2["late"], g2["latePct"], g2["early"], g2["missing"]) == (10, 0, 0.0, 0, 0)
        assert (g2["otHours"], g2["otDays"], g2["avgLateMin"], g2["shortShift"], g2["lateWithOt"]) == (0.0, 0, 0.0, 0, 0)

    def test_the_average_late_minutes_only_counts_late_days(self, dataset, storage):
        rows = by_emp(employee_rows(*self.window()))
        assert rows["G3"]["avgLateMin"] == 10.0        # two late days of 10, eight on time days that do not dilute it
        assert rows["L1"]["avgLateMin"] == 30.0

    def test_rest_days_are_not_scheduled_days(self, dataset, storage):
        l2 = by_emp(employee_rows(*self.window()))["L2"]
        assert l2["scheduled"] == 5          # five days at work and three rest days
        assert l2["latePct"] == 0.0

    def test_holidays_are_not_scheduled_days_but_leave_and_missing_punches_are(self, storage):
        fx.add_employee(storage, "X", "Xavier", "IT")
        for off, code in ((1, "H"), (2, "V"), (3, "M"), (4, "P"), (5, "R")):
            fx.add_day(storage, "X", iso(off), code)
        x = employee_rows(iso(10), iso(1))[0]
        assert x["scheduled"] == 3 and x["missing"] == 1

    def test_an_early_leave_is_counted_even_on_a_day_that_was_coded_late(self, dataset, storage):
        # G1 left early on two days that were coded L (late wins the code): they must still count as early
        g1 = by_emp(employee_rows(*self.window()))["G1"]
        assert g1["early"] == 2

    def test_percentages_are_rounded_to_one_decimal(self, storage):
        fx.add_employee(storage, "X", "Xavier", "IT")
        for off in range(1, 4):
            fx.add_day(storage, "X", iso(off), "L" if off == 1 else "P", late=10 if off == 1 else 0)
        assert employee_rows(iso(5), iso(1))[0]["latePct"] == 33.3

    def test_overtime_hours_are_rounded_to_one_decimal(self, storage):
        fx.add_employee(storage, "X", "Xavier", "IT")
        fx.add_day(storage, "X", iso(1), "P", ot=50)
        assert employee_rows(iso(5), iso(1))[0]["otHours"] == 0.8

    def test_an_employee_with_only_rest_days_has_zero_percentages_not_an_error(self, storage):
        fx.add_employee(storage, "X", "Xavier", "IT")
        fx.add_day(storage, "X", iso(1), "R")
        x = employee_rows(iso(5), iso(1))[0]
        assert x["scheduled"] == 0 and x["latePct"] == 0.0 and x["earlyPct"] == 0.0 and x["otPct"] == 0.0

    def test_the_average_late_minutes_is_a_float(self, dataset, storage):
        for r in employee_rows(*self.window()):
            assert isinstance(r["avgLateMin"], float)

    def test_every_row_has_every_field_the_api_and_reports_read(self, dataset, storage):
        expected = {"empNo", "name", "dept", "grade", "company", "scheduled", "late", "latePct", "early", "earlyPct",
                    "missing", "otHours", "otDays", "otPct", "avgLateMin", "shortShift", "lateWithOt"}
        for r in employee_rows(*self.window()):
            assert set(r) == expected


class TestEmployeeRowsWindow:
    def test_both_ends_of_the_range_are_included(self, storage):
        fx.add_employee(storage, "X", "Xavier", "IT")
        for off in (0, 1, 2, 3):
            fx.add_day(storage, "X", iso(off), "P")
        assert employee_rows(iso(2), iso(1))[0]["scheduled"] == 2
        assert employee_rows(iso(3), iso(0))[0]["scheduled"] == 4

    def test_days_outside_the_range_are_ignored(self, dataset, storage):
        rows = employee_rows(iso(3), iso(1))
        assert by_emp(rows)["G2"]["scheduled"] == 3

    def test_an_employee_with_no_days_in_the_range_is_not_listed(self, dataset, storage):
        assert employee_rows(iso(60), iso(40)) == []

    def test_an_employee_with_no_attendance_at_all_is_never_listed(self, storage):
        fx.add_employee(storage, "X", "Xavier", "IT")
        assert employee_rows(iso(30), iso(0)) == []

    def test_a_period_range_that_is_not_near_today_works(self, storage):
        fx.add_employee(storage, "X", "Xavier", "IT")
        fx.add_day(storage, "X", "2026-08-19", "P")
        fx.add_day(storage, "X", "2026-09-18", "L", late=10)
        fx.add_day(storage, "X", "2026-09-19", "L", late=10)       # the next period
        x = employee_rows("2026-08-19", "2026-09-18")[0]
        assert x["scheduled"] == 2 and x["late"] == 1


class TestEmployeeRowsFilters:
    def ids(self, **kw):
        return sorted(r["empNo"] for r in employee_rows(iso(10), iso(1), **kw))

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
        weeks = employee_weekly_hours("W", "2026-08-10", "2026-08-31")
        assert weeks == [
            {"weekStart": "2026-08-17", "weekEnd": "2026-08-21", "daysPresent": 5, "totalHours": 42.5, "avgHoursPerDay": 8.5},
            {"weekStart": "2026-08-24", "weekEnd": "2026-08-25", "daysPresent": 2, "totalHours": 18.0, "avgHoursPerDay": 9.0},
        ]

    def test_weeks_come_oldest_first(self, storage):
        self.seed(storage, self.ISO_WEEK_ROWS)
        starts = [w["weekStart"] for w in employee_weekly_hours("W", "2026-08-01", "2026-08-31")]
        assert starts == sorted(starts)

    def test_rest_days_holidays_leave_and_missing_punches_are_not_counted(self, storage):
        self.seed(storage, [("2026-08-17", "P", "09:00:00", "17:00:00"), ("2026-08-18", "R", "09:00:00", "17:00:00"),
                            ("2026-08-19", "H", "09:00:00", "17:00:00"), ("2026-08-20", "V", "09:00:00", "17:00:00"),
                            ("2026-08-21", "M", "09:00:00", "17:00:00")])
        (week,) = employee_weekly_hours("W", "2026-08-10", "2026-08-31")
        assert week["daysPresent"] == 1 and week["totalHours"] == 8.0

    def test_a_day_with_only_one_punch_is_not_counted(self, storage):
        self.seed(storage, [("2026-08-17", "P", "09:00:00", "17:00:00"), ("2026-08-18", "P", "09:00:00", None),
                            ("2026-08-19", "P", None, "17:00:00")])
        (week,) = employee_weekly_hours("W", "2026-08-10", "2026-08-31")
        assert week["daysPresent"] == 1

    def test_seconds_count_and_the_total_is_rounded_to_one_decimal(self, storage):
        self.seed(storage, [("2026-08-17", "P", "09:00:00", "17:20:00")])      # 8h20m = 8.333...
        (week,) = employee_weekly_hours("W", "2026-08-10", "2026-08-31")
        assert week["totalHours"] == 8.3 and week["avgHoursPerDay"] == 8.3

    def test_only_the_requested_employee_and_range_are_included(self, storage):
        self.seed(storage, self.ISO_WEEK_ROWS)
        fx.add_employee(storage, "Z", "Zara", "IT")
        fx.add_day(storage, "Z", "2026-08-17", "P")
        weeks = employee_weekly_hours("W", "2026-08-24", "2026-08-24")
        assert len(weeks) == 1 and weeks[0]["daysPresent"] == 1 and weeks[0]["totalHours"] == 9.0

    def test_no_clocked_days_gives_an_empty_list(self, storage):
        fx.add_employee(storage, "W", "Wasim", "IT")
        assert employee_weekly_hours("W", "2026-08-01", "2026-08-31") == []
        assert employee_weekly_hours("nobody", "2026-08-01", "2026-08-31") == []

    def test_a_pay_period_anchor_groups_into_seven_day_chunks_from_the_nineteenth(self, storage):
        rows = [("2026-08-19", "P", "09:00:00", "17:00:00"), ("2026-08-20", "P", "09:00:00", "17:00:00"),
                ("2026-08-24", "P", "09:00:00", "17:00:00"), ("2026-08-25", "P", "09:00:00", "17:00:00"),
                ("2026-08-26", "P", "09:00:00", "17:00:00"), ("2026-09-01", "P", "09:00:00", "17:00:00")]
        self.seed(storage, rows)
        chunks = employee_weekly_hours("W", "2026-08-19", "2026-09-18", period_anchor="2026-08-19")
        assert [(c["weekStart"], c["weekEnd"], c["daysPresent"]) for c in chunks] == [
            ("2026-08-19", "2026-08-25", 4), ("2026-08-26", "2026-09-01", 2)]

    def test_without_the_anchor_the_same_days_fall_into_calendar_weeks(self, storage):
        rows = [("2026-08-19", "P", "09:00:00", "17:00:00"), ("2026-08-24", "P", "09:00:00", "17:00:00"),
                ("2026-08-26", "P", "09:00:00", "17:00:00"), ("2026-09-01", "P", "09:00:00", "17:00:00")]
        self.seed(storage, rows)
        weeks = employee_weekly_hours("W", "2026-08-19", "2026-09-18")
        assert [(w["weekStart"], w["daysPresent"]) for w in weeks] == [
            ("2026-08-19", 1), ("2026-08-24", 2), ("2026-09-01", 1)]

    def test_a_week_that_crosses_a_year_end_is_one_iso_week(self, storage):
        self.seed(storage, [("2026-12-30", "P", "09:00:00", "17:00:00"), ("2026-12-31", "P", "09:00:00", "17:00:00"),
                            ("2027-01-01", "P", "09:00:00", "17:00:00")])
        (week,) = employee_weekly_hours("W", "2026-12-28", "2027-01-03")
        assert week["daysPresent"] == 3 and week["weekStart"] == "2026-12-30" and week["weekEnd"] == "2027-01-01"



class TestEmployeeScope:
    """The scope as SQL: what the clause says, with values always passed as parameters."""

    def test_no_restriction_is_no_clause(self):
        assert EmployeeScope().clause() == ("", [])

    def test_a_department_and_a_company_are_independent_filters(self):
        assert EmployeeScope.of(dept="IT").clause() == ("AND e.dept = %s", ["IT"])
        assert EmployeeScope.of(company="X").clause() == ("AND e.company = %s", ["X"])
        assert EmployeeScope.of(dept="IT", company="X").clause() == ("AND e.dept = %s AND e.company = %s", ["IT", "X"])

    def test_the_table_alias_can_be_changed_or_dropped(self):
        assert EmployeeScope.of(dept="IT").clause("emp") == ("AND emp.dept = %s", ["IT"])
        assert EmployeeScope.of(dept="IT").clause("") == ("AND dept = %s", ["IT"])

    def test_department_grants_match_company_and_department_together(self):
        sql, params = EmployeeScope.of(dept_scope=[("A", "x"), (None, "y")]).clause()
        assert sql == "AND ((COALESCE(e.company, '') = %s AND e.dept = %s) OR (COALESCE(e.company, '') = %s AND e.dept = %s))"
        assert params == ["A", "x", "", "y"]

    def test_company_grants_use_an_in_list(self):
        assert EmployeeScope.of(company_scope=["A", "B"]).clause() == ("AND e.company IN (%s, %s)", ["A", "B"])

    def test_empty_grants_match_nothing(self):
        for scope in (EmployeeScope.of(dept_scope=[]), EmployeeScope.of(company_scope=[])):
            assert scope.matches_nothing and scope.clause() == ("AND 1=0", [])

    def test_plain_filters_and_non_empty_grants_match_something(self):
        for scope in (EmployeeScope(), EmployeeScope.of(dept="x"), EmployeeScope.of(company_scope=["A"])):
            assert not scope.matches_nothing

    def test_grants_take_priority_over_the_plain_filters(self):
        assert EmployeeScope.of(dept="HR", company_scope=["A"]).clause() == ("AND e.company IN (%s)", ["A"])
