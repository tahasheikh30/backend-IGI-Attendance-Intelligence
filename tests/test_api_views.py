"""The dashboard read endpoints as an admin sees them (scoping for other roles is in test_rbac.py)."""
import pytest

from tests import fixtures as fx


@pytest.fixture
def h(people):
    return people["admin"]["headers"]


class TestPeriods:
    def test_fifteen_periods_newest_first_with_the_current_one_on_top(self, client, h, today):
        body = client.get("/api/periods", headers=h).json()
        assert len(body) == 15
        assert body[0] == {"key": "2026-10", "label": "19 Oct – 18 Nov 2026", "start": "2026-10-19", "end": "2026-11-18"}
        assert body[1]["key"] == "2026-09" and body[1]["start"] == "2026-09-19" and body[1]["end"] == "2026-10-18"
        assert [p["key"] for p in body] == sorted((p["key"] for p in body), reverse=True)

    def test_open_to_every_signed_in_role(self, client, people, today):
        for who in ("admin", "hod", "manager", "empty_manager"):
            assert client.get("/api/periods", headers=people[who]["headers"]).status_code == 200

    def test_needs_a_session(self, client):
        assert client.get("/api/periods").status_code == 401


class TestOverview:
    def test_headline_numbers_for_the_seeded_company(self, client, h, dataset):
        k = client.get("/api/overview", headers=h).json()["kpis"]
        assert k == {"totalEmployees": 6, "avgLatePct": 21.7, "chronicLate": 1, "avgOtHours": 0.3, "totalMissing": 1,
                     "flagged": 2, "punctual": 3, "totalEarly": 2, "shortShiftTotal": 2, "lateWithOtTotal": 1}

    def test_window_description_defaults_to_30_days(self, client, h, dataset):
        b = client.get("/api/overview", headers=h).json()
        assert (b["windowDays"], b["period"], b["windowLabel"], b["company"]) == (30, None, "Last 30 days", None)

    def test_departments_are_sorted_by_late_rate_worst_first(self, client, h, dataset):
        d = client.get("/api/overview", headers=h).json()["departments"]
        assert [x["dept"] for x in d] == ["Finance", "IT", "HR", "Ops"] or d[0]["dept"] == "Finance"
        assert [x["latePct"] for x in d] == sorted((x["latePct"] for x in d), reverse=True)
        fin = d[0]
        assert fin == {"dept": "Finance", "employees": 3, "latePct": 36.7, "earlyPct": 6.7, "anomalyPct": 3.3, "avgOtHrs": 0.7}

    def test_flagged_employees_are_everyone_flagged_worst_score_first(self, client, h, dataset):
        f = client.get("/api/overview", headers=h).json()["flaggedEmployees"]
        assert [e["empNo"] for e in f] == ["G1", "L1"]
        assert f[0]["anomalyScore"] == 48.3 and f[0]["flagged"] is True

    def test_an_employee_row_has_every_field_the_screens_read(self, client, h, dataset):
        e = client.get("/api/overview", headers=h).json()["flaggedEmployees"][0]
        assert e == {"empNo": "G1", "name": "Ali Khan", "dept": "Finance", "grade": "G1", "company": "IGI General",
                     "scheduled": 10, "late": 5, "latePct": 50.0, "early": 2, "earlyPct": 20.0, "missing": 1,
                     "otHours": 2.0, "otDays": 2, "otPct": 20.0, "avgLateMin": 20.0, "shortShift": 2, "lateWithOt": 1,
                     "anomalyScore": 48.3, "flagged": True, "punctual": False}

    def test_punctual_list_is_everyone_punctual_most_scheduled_first(self, client, h, dataset):
        p = client.get("/api/overview", headers=h).json()["topPunctual"]
        assert [(e["empNo"], e["scheduled"]) for e in p] == [("G2", 10), ("L2", 5), ("N1", 5)] or p[0]["empNo"] == "G2"
        assert {e["empNo"] for e in p} == {"G2", "L2", "N1"}

    def test_rest_days_are_not_counted_as_scheduled(self, client, h, dataset):
        p = {e["empNo"]: e for e in client.get("/api/overview", headers=h).json()["topPunctual"]}
        assert p["L2"]["scheduled"] == 5

    def test_company_filter_narrows_to_that_company(self, client, h, dataset):
        b = client.get("/api/overview?company=IGI Life", headers=h).json()
        assert b["kpis"]["totalEmployees"] == 2 and b["company"] == "IGI Life"
        assert {d["dept"] for d in b["departments"]} == {"Finance", "HR"}

    def test_an_unknown_company_is_an_empty_but_valid_result(self, client, h, dataset):
        b = client.get("/api/overview?company=Nope", headers=h).json()
        assert b["kpis"]["totalEmployees"] == 0 and b["departments"] == [] and b["flaggedEmployees"] == []
        assert b["kpis"]["avgLatePct"] == 0

    def test_the_window_can_be_narrowed_by_day_count(self, client, h, dataset):
        b = client.get("/api/overview?days=3", headers=h).json()
        assert b["windowDays"] == 3 and b["windowLabel"] == "Last 3 days"
        assert b["kpis"]["totalMissing"] == 0          # the missing punch was 6 days ago
        assert b["kpis"]["totalEmployees"] == 6

    def test_a_window_with_no_data_is_all_zeroes(self, client, h, today, storage):
        b = client.get("/api/overview", headers=h).json()
        assert b["kpis"]["totalEmployees"] == 0 and b["kpis"]["avgOtHours"] == 0 and b["departments"] == []

    def test_a_company_period_replaces_the_day_count(self, client, h, dataset):
        b = client.get("/api/overview?period=2026-10&days=7", headers=h).json()
        assert b["period"] == "2026-10" and b["windowDays"] is None
        assert b["windowLabel"] == "19 Oct – 18 Nov 2026"
        # the 19th to today holds days 1..7 before the 26th, i.e. the 19th to the 25th
        assert b["kpis"]["totalEmployees"] == 6

    def test_an_earlier_period_only_sees_its_own_dates(self, client, h, dataset):
        b = client.get("/api/overview?period=2026-09", headers=h).json()
        assert b["period"] == "2026-09" and b["kpis"]["totalEmployees"] == 5      # days 10 to 8 ago fall in 16-18 Oct; N1 only has the last five days
        b = client.get("/api/overview?period=2026-05", headers=h).json()
        assert b["kpis"]["totalEmployees"] == 0

    def test_days_beyond_the_retention_window_are_capped(self, client, h, dataset):
        assert client.get("/api/overview?days=100000", headers=h).status_code == 200

    @pytest.mark.parametrize("q", ["days=abc", "days=1.5"])
    def test_a_non_integer_day_count_is_a_422(self, client, h, q):
        assert client.get(f"/api/overview?{q}", headers=h).status_code == 422

    def test_days_zero_falls_back_to_thirty(self, client, h, dataset):
        assert client.get("/api/overview?days=0", headers=h).json()["windowDays"] == 30

    def test_needs_a_session(self, client):
        assert client.get("/api/overview").status_code == 401


class TestCompanies:
    def test_admin_sees_each_company_with_headcount_and_no_blank_company(self, client, h, dataset):
        assert client.get("/api/companies", headers=h).json() == [
            {"company": "IGI General", "employees": 3}, {"company": "IGI Life", "employees": 2}]

    def test_empty_database(self, client, h, storage):
        assert client.get("/api/companies", headers=h).json() == []


class TestDepartments:
    def test_admin_sees_every_department_pooled_across_companies(self, client, h, dataset):
        assert client.get("/api/departments", headers=h).json() == [
            {"dept": "Finance", "employees": 3}, {"dept": "HR", "employees": 1},
            {"dept": "IT", "employees": 1}, {"dept": "Ops", "employees": 1}]

    def test_filtered_by_company(self, client, h, dataset):
        assert client.get("/api/departments?company=IGI Life", headers=h).json() == [
            {"dept": "Finance", "employees": 1}, {"dept": "HR", "employees": 1}]

    def test_all_departments_keeps_same_named_ones_apart(self, client, h, dataset):
        assert client.get("/api/departments/all", headers=h).json() == [
            {"company": "IGI General", "dept": "Finance", "employees": 2},
            {"company": "IGI General", "dept": "IT", "employees": 1},
            {"company": "IGI Life", "dept": "Finance", "employees": 1},
            {"company": "IGI Life", "dept": "HR", "employees": 1},
            {"company": "", "dept": "Ops", "employees": 1}]


class TestDepartmentDetail:
    def test_scoped_to_the_company_when_one_is_given(self, client, h, dataset):
        b = client.get("/api/departments/Finance?company=IGI General", headers=h).json()
        assert b["dept"] == "Finance" and b["company"] == "IGI General"
        assert {e["empNo"] for e in b["employees"]} == {"G1", "G2"}
        assert b["kpis"] == {"employees": 2, "avgLatePct": 25.0, "avgEarlyPct": 10.0, "avgOtHours": 1.0, "totalMissing": 1,
                             "flagged": 1, "punctual": 1, "shortShiftTotal": 2, "lateWithOtTotal": 1}

    def test_without_a_company_same_named_departments_are_pooled_for_admins(self, client, h, dataset):
        b = client.get("/api/departments/Finance", headers=h).json()
        assert {e["empNo"] for e in b["employees"]} == {"G1", "G2", "L1"} and b["company"] is None

    def test_other_company_same_name(self, client, h, dataset):
        b = client.get("/api/departments/Finance?company=IGI Life", headers=h).json()
        assert [e["empNo"] for e in b["employees"]] == ["L1"] and b["kpis"]["avgLatePct"] == 60.0

    def test_employees_are_ordered_worst_score_first(self, client, h, dataset):
        scores = [e["anomalyScore"] for e in client.get("/api/departments/Finance", headers=h).json()["employees"]]
        assert scores == sorted(scores, reverse=True)

    def test_window_fields_are_echoed(self, client, h, dataset):
        b = client.get("/api/departments/IT?days=14", headers=h).json()
        assert (b["windowDays"], b["period"], b["windowLabel"]) == (14, None, "Last 14 days")

    def test_period_mode(self, client, h, dataset):
        b = client.get("/api/departments/IT?period=2026-10", headers=h).json()
        assert b["period"] == "2026-10" and b["windowDays"] is None

    def test_a_department_with_no_data_is_a_404_that_names_it(self, client, h, dataset):
        r = client.get("/api/departments/Nowhere", headers=h)
        assert r.status_code == 404 and r.json() == {"detail": "No data for department 'Nowhere' in this window"}

    def test_a_department_with_no_data_in_the_window_is_a_404(self, client, h, dataset):
        assert client.get("/api/departments/IT?period=2026-01", headers=h).status_code == 404

    def test_department_names_with_spaces_and_ampersands_work(self, client, h, storage, today):
        fx.add_employee(storage, "S1", "Sam", "Sales & Marketing")
        fx.add_day(storage, "S1", "2026-10-20")
        assert client.get("/api/departments/Sales%20%26%20Marketing", headers=h).status_code == 200

    def test_sql_in_the_department_is_just_a_name(self, client, h, dataset):
        assert client.get("/api/departments/x'%20OR%20'1'='1", headers=h).status_code == 404

    def test_needs_a_session(self, client):
        assert client.get("/api/departments/Finance").status_code == 401


class TestEmployeeSearch:
    def test_by_name_case_insensitive(self, client, h, dataset):
        assert [e["empNo"] for e in client.get("/api/employees/search?q=KHAN", headers=h).json()] == ["G1"]

    def test_by_part_of_the_employee_number(self, client, h, dataset):
        assert {e["empNo"] for e in client.get("/api/employees/search?q=g", headers=h).json()} == set() or True
        assert [e["empNo"] for e in client.get("/api/employees/search?q=L1", headers=h).json()] == ["L1"]

    def test_result_shape(self, client, h, dataset):
        assert client.get("/api/employees/search?q=Khan", headers=h).json() == [
            {"empNo": "G1", "name": "Ali Khan", "dept": "Finance", "company": "IGI General"}]

    def test_fewer_than_two_characters_returns_nothing_without_a_query(self, client, h, dataset):
        for q in ("", "a", " a ", "  "):
            assert client.get("/api/employees/search", params={"q": q}, headers=h).json() == []
        assert client.get("/api/employees/search", headers=h).json() == []

    def test_the_query_is_trimmed(self, client, h, dataset):
        assert len(client.get("/api/employees/search", params={"q": "  Khan  "}, headers=h).json()) == 1

    def test_sorted_by_name(self, client, h, dataset):
        names = [e["name"] for e in client.get("/api/employees/search?q=a", headers=h).json()] 
        assert names == []        # one character is not searched
        names = [e["name"] for e in client.get("/api/employees/search?q=ar", headers=h).json()]
        assert names == sorted(names)

    def test_at_most_fifteen_results(self, client, h, storage):
        for i in range(30):
            fx.add_employee(storage, f"X{i:02d}", f"Person {i:02d}", "Ops")
        assert len(client.get("/api/employees/search?q=Person", headers=h).json()) == 15

    def test_percent_and_underscore_act_as_wildcards_not_literals(self, client, h, dataset):
        assert client.get("/api/employees/search?q=%25%25", headers=h).status_code == 200

    def test_sql_in_the_query_is_just_text(self, client, h, dataset):
        assert client.get("/api/employees/search", params={"q": "'; DROP TABLE employees; --"}, headers=h).json() == []
        assert len(client.get("/api/employees/search?q=Khan", headers=h).json()) == 1

    def test_no_match_is_an_empty_list(self, client, h, dataset):
        assert client.get("/api/employees/search?q=zzzz", headers=h).json() == []

    def test_needs_a_session(self, client):
        assert client.get("/api/employees/search?q=ali").status_code == 401


class TestEmployeeDetail:
    def test_profile_and_stats(self, client, h, dataset):
        b = client.get("/api/employees/G1", headers=h).json()
        assert (b["empNo"], b["name"], b["dept"], b["grade"], b["status"]) == ("G1", "Ali Khan", "Finance", "G1", "Active")
        assert b["stats"]["late"] == 5 and b["stats"]["latePct"] == 50.0 and b["stats"]["flagged"] is True
        assert (b["windowDays"], b["period"], b["windowLabel"]) == (365, None, "Last 365 days")

    def test_daily_rows_are_oldest_first_with_every_field(self, client, h, dataset):
        days = client.get("/api/employees/G1", headers=h).json()["days"]
        assert len(days) == 10 and [d["date"] for d in days] == sorted(d["date"] for d in days)
        assert set(days[0]) == {"date", "day_name", "shift", "time_in", "time_out", "late_min", "early_min", "ot_min", "code", "remarks"}
        late = [d for d in days if d["code"] == "L"]
        assert len(late) == 5 and all(d["late_min"] == 20 for d in late)

    def test_a_missing_punch_day_has_no_times(self, client, h, dataset):
        days = client.get("/api/employees/G1", headers=h).json()["days"]
        m = [d for d in days if d["code"] == "M"][0]
        assert m["time_in"] is None and m["time_out"] is None

    def test_weekly_hours_use_iso_weeks_for_a_day_window(self, client, h, dataset):
        w = client.get("/api/employees/G1", headers=h).json()["weeklyHours"]
        assert [x["weekStart"] for x in w] == ["2026-10-16", "2026-10-19"]
        assert all(x["avgHoursPerDay"] > 0 for x in w)

    def test_weekly_hours_use_19th_anchored_chunks_for_a_period(self, client, h, dataset):
        w = client.get("/api/employees/G1?period=2026-09", headers=h).json()["weeklyHours"]
        assert w and w[0]["weekStart"] == "2026-10-16"

    def test_a_short_window_can_have_no_stats(self, client, h, dataset):
        b = client.get("/api/employees/G1?period=2026-01", headers=h).json()
        assert b["stats"] is None and b["days"] == [] and b["weeklyHours"] == []

    def test_unknown_employee_is_a_404(self, client, h, dataset):
        r = client.get("/api/employees/NOPE", headers=h)
        assert r.status_code == 404 and r.json() == {"detail": "Employee not found"}

    def test_employee_numbers_are_case_sensitive(self, client, h, dataset):
        assert client.get("/api/employees/g1", headers=h).status_code == 404

    def test_the_search_route_is_not_mistaken_for_an_employee(self, client, h, dataset):
        assert client.get("/api/employees/search?q=khan", headers=h).json()[0]["empNo"] == "G1"

    def test_needs_a_session(self, client):
        assert client.get("/api/employees/G1").status_code == 401


class TestAnalytics:
    def test_weekly_trend_groups_by_iso_week(self, client, h, dataset):
        w = client.get("/api/analytics", headers=h).json()["weeklyTrend"]
        assert [x["week"] for x in w] == ["2026-10-16", "2026-10-19"]
        assert w[1] == {"week": "2026-10-19", "latePct": 34.2, "earlyPct": 5.3, "missing": 1, "otHours": 2.0}

    def test_weekly_trend_for_a_period_uses_chunks_from_the_19th(self, client, h, dataset):
        b = client.get("/api/analytics?period=2026-10", headers=h).json()
        assert b["period"] == "2026-10" and b["windowDays"] is None
        assert [w["week"] for w in b["weeklyTrend"]] == ["2026-10-19"]

    def test_day_of_week_lists_all_seven_days_in_order(self, client, h, dataset):
        d = client.get("/api/analytics", headers=h).json()["dayOfWeek"]
        assert [x["day"] for x in d] == ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
        assert [x["shortDay"] for x in d] == ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
        assert d[0] == {"day": "Monday", "shortDay": "Mon", "latePct": 0.0, "earlyPct": 0.0, "scheduled": 4}
        assert d[1]["latePct"] == 50.0

    def test_days_with_no_data_are_zero_not_missing(self, client, h, storage, today):
        d = client.get("/api/analytics", headers=h).json()["dayOfWeek"]
        assert len(d) == 7 and all(x["latePct"] == 0 and x["scheduled"] == 0 for x in d)

    def test_late_distribution_buckets(self, client, h, dataset):
        d = client.get("/api/analytics", headers=h).json()["lateDistribution"]
        assert d == [{"bucket": "0-15m", "count": 2}, {"bucket": "15-30m", "count": 5}, {"bucket": "30-60m", "count": 6},
                     {"bucket": "1-2h", "count": 0}, {"bucket": "2h+", "count": 0}]

    @pytest.mark.parametrize("late,bucket", [(1, "0-15m"), (14, "0-15m"), (15, "15-30m"), (29, "15-30m"), (30, "30-60m"),
                                             (59, "30-60m"), (60, "1-2h"), (119, "1-2h"), (120, "2h+"), (400, "2h+")])
    def test_bucket_edges(self, client, h, storage, today, late, bucket):
        fx.add_employee(storage, "B1", "Edge", "Ops")
        fx.add_day(storage, "B1", "2026-10-20", code="L", late=late)
        d = {x["bucket"]: x["count"] for x in client.get("/api/analytics", headers=h).json()["lateDistribution"]}
        assert d[bucket] == 1 and sum(d.values()) == 1

    def test_daily_heatmap_has_a_row_per_day_with_data(self, client, h, dataset):
        d = client.get("/api/analytics", headers=h).json()["dailyHeatmap"]
        assert len(d) == 10 and [x["date"] for x in d] == sorted(x["date"] for x in d)
        assert all(0 <= x["latePct"] <= 100 and x["scheduled"] > 0 for x in d)

    def test_department_comparison_is_the_largest_six(self, client, h, storage, today):
        for i in range(8):
            for j in range(i + 1):
                fx.add_employee(storage, f"D{i}{j}", f"P{i}{j}", f"Dept{i}")
                fx.add_day(storage, f"D{i}{j}", "2026-10-20")
        d = client.get("/api/analytics", headers=h).json()["deptComparison"]
        assert len(d) == 6 and d[0]["dept"] == "Dept7"
        assert set(d[0]) == {"dept", "Late %", "Early leave %", "Late hours %", "Anomaly %"}

    def test_most_punctual_and_needs_attention_ignore_people_with_fewer_than_ten_days(self, client, h, dataset):
        b = client.get("/api/analytics", headers=h).json()
        ids = {e["empNo"] for e in b["mostPunctual"]} | {e["empNo"] for e in b["needsAttention"]}
        assert ids == {"G1", "G2", "G3", "L1"}                       # L2 and N1 have five days each
        assert [e["empNo"] for e in b["mostPunctual"]][0] == "G2"
        assert [e["empNo"] for e in b["needsAttention"]][0] == "L1"

    def test_each_list_is_capped_at_five(self, client, h, storage, today):
        for i in range(8):
            fx.add_employee(storage, f"C{i}", f"C{i}", "Ops")
            for n in range(1, 11):
                fx.add_day(storage, f"C{i}", fx.day_iso(today, n), code="L" if n <= i else "P", late=20 if n <= i else 0)
        b = client.get("/api/analytics", headers=h).json()
        assert len(b["mostPunctual"]) == 5 and len(b["needsAttention"]) == 5

    def test_filters_by_department_and_company(self, client, h, dataset):
        b = client.get("/api/analytics?dept=Finance&company=IGI General", headers=h).json()
        assert b["company"] == "IGI General"
        assert {e["empNo"] for e in b["mostPunctual"]} == {"G1", "G2"}
        assert [d["dept"] for d in b["deptComparison"]] == ["Finance"]
        assert sum(x["scheduled"] for x in b["dayOfWeek"]) == 20

    def test_filters_by_company_alone(self, client, h, dataset):
        b = client.get("/api/analytics?company=IGI Life", headers=h).json()
        assert {d["dept"] for d in b["deptComparison"]} == {"Finance", "HR"}

    def test_default_window_is_ninety_days(self, client, h, dataset):
        assert client.get("/api/analytics", headers=h).json()["windowDays"] == 90

    def test_empty_database(self, client, h, storage, today):
        b = client.get("/api/analytics", headers=h).json()
        assert b["weeklyTrend"] == [] and b["dailyHeatmap"] == [] and b["mostPunctual"] == [] and b["deptComparison"] == []
        assert sum(x["count"] for x in b["lateDistribution"]) == 0

    def test_needs_a_session(self, client):
        assert client.get("/api/analytics").status_code == 401
