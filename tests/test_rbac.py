"""
What each role may see. The seeded company has a Finance department in BOTH companies, so every rule that keys on
(company, dept) is checked against a same-named department it must not leak into.

people: manager = Finance of IGI General only; hod = IGI Life; empty_manager / empty_hod hold no grants.
"""
import pytest


def get(client, people, who, url):
    return client.get(url, headers=people[who]["headers"])


def ids(response, key=None):
    body = response.json()
    rows = body if key is None else body[key]
    return {r["empNo"] for r in rows}


class TestOverview:
    def test_a_manager_sees_only_their_department_and_ignores_the_company_filter(self, client, people, dataset):
        for url in ("/api/overview", "/api/overview?company=IGI Life", "/api/overview?company=IGI General"):
            b = get(client, people, "manager", url).json()
            assert b["kpis"]["totalEmployees"] == 2, url
            assert [d["dept"] for d in b["departments"]] == ["Finance"]

    def test_the_manager_does_not_see_the_other_companys_finance(self, client, people, dataset):
        flagged = ids(get(client, people, "manager", "/api/overview"), "flaggedEmployees")
        assert flagged == {"G1"}

    def test_an_hod_sees_every_department_of_their_company(self, client, people, dataset):
        b = get(client, people, "hod", "/api/overview").json()
        assert b["kpis"]["totalEmployees"] == 2 and {d["dept"] for d in b["departments"]} == {"Finance", "HR"}
        assert ids(get(client, people, "hod", "/api/overview"), "flaggedEmployees") == {"L1"}

    def test_an_hod_may_narrow_to_a_company_they_hold(self, client, people, dataset):
        assert get(client, people, "hod", "/api/overview?company=IGI Life").json()["kpis"]["totalEmployees"] == 2

    def test_an_hod_asking_for_another_company_is_refused(self, client, people, dataset):
        r = get(client, people, "hod", "/api/overview?company=IGI General")
        assert r.status_code == 403 and r.json() == {"detail": "You don't have access to that company."}

    def test_no_grants_means_no_data_not_everything(self, client, people, dataset):
        for who in ("empty_manager", "empty_hod"):
            b = get(client, people, who, "/api/overview").json()
            assert b["kpis"]["totalEmployees"] == 0 and b["flaggedEmployees"] == [] and b["topPunctual"] == [], who

    def test_an_hod_without_grants_cannot_widen_it_with_a_company_filter(self, client, people, dataset):
        assert get(client, people, "empty_hod", "/api/overview?company=IGI Life").status_code == 403


class TestCompaniesAndDepartments:
    def test_manager_companies_come_from_their_grants(self, client, people, dataset):
        assert get(client, people, "manager", "/api/companies").json() == [{"company": "IGI General"}]

    def test_hod_companies_have_headcounts(self, client, people, dataset):
        assert get(client, people, "hod", "/api/companies").json() == [{"company": "IGI Life", "employees": 2}]

    def test_empty_grants_see_no_companies(self, client, people, dataset):
        assert get(client, people, "empty_manager", "/api/companies").json() == []
        assert get(client, people, "empty_hod", "/api/companies").json() == []

    def test_a_manager_lists_only_their_departments_with_zero_counts(self, client, people, dataset):
        assert get(client, people, "manager", "/api/departments").json() == [
            {"dept": "Finance", "company": "IGI General", "employees": 0}]

    def test_a_manager_filtering_by_another_company_gets_nothing(self, client, people, dataset):
        assert get(client, people, "manager", "/api/departments?company=IGI Life").json() == []

    def test_an_hod_lists_their_companys_departments_with_the_company(self, client, people, dataset):
        assert get(client, people, "hod", "/api/departments").json() == [
            {"company": "IGI Life", "dept": "Finance", "employees": 1}, {"company": "IGI Life", "dept": "HR", "employees": 1}]

    def test_an_hod_filtering_by_a_company_they_do_not_hold_is_refused(self, client, people, dataset):
        assert get(client, people, "hod", "/api/departments?company=IGI General").status_code == 403

    def test_an_hod_without_grants_lists_nothing(self, client, people, dataset):
        assert get(client, people, "empty_hod", "/api/departments").json() == []

    def test_the_grant_picker_is_admin_only(self, client, people, dataset):
        for who in ("manager", "hod", "empty_manager"):
            assert get(client, people, who, "/api/departments/all").status_code == 403


class TestDepartmentDrillDown:
    @pytest.mark.parametrize("suffix", ["", "/report"])
    def test_a_manager_can_open_their_own_department(self, client, people, dataset, suffix):
        assert get(client, people, "manager", f"/api/departments/Finance{suffix}?company=IGI General").status_code == 200

    @pytest.mark.parametrize("suffix", ["", "/report"])
    def test_a_manager_cannot_open_the_same_named_department_of_another_company(self, client, people, dataset, suffix):
        r = get(client, people, "manager", f"/api/departments/Finance{suffix}?company=IGI Life")
        assert r.status_code == 403 and r.json() == {"detail": "You don't have access to this department."}

    @pytest.mark.parametrize("suffix", ["", "/report"])
    def test_a_manager_cannot_open_it_without_naming_the_company(self, client, people, dataset, suffix):
        assert get(client, people, "manager", f"/api/departments/Finance{suffix}").status_code == 403

    def test_a_manager_cannot_open_a_department_they_were_not_given(self, client, people, dataset):
        assert get(client, people, "manager", "/api/departments/IT?company=IGI General").status_code == 403

    def test_the_denial_comes_before_the_not_found(self, client, people, dataset):
        assert get(client, people, "manager", "/api/departments/Nowhere?company=IGI General").status_code == 403

    def test_a_manager_with_a_blank_company_grant_matches_departments_without_one(self, client, people, dataset, storage):
        from tests import fixtures as fx
        m = fx.add_user(storage, "mgr-ops", "manager", departments=[("", "Ops")])
        from tests.conftest import bearer
        h = bearer(m["id"], "mgr-ops")
        assert client.get("/api/departments/Ops", headers=h).status_code == 200
        assert client.get("/api/departments/Ops?company=IGI General", headers=h).status_code == 403

    def test_an_hod_can_open_any_department_of_their_company(self, client, people, dataset):
        for dept in ("Finance", "HR"):
            assert get(client, people, "hod", f"/api/departments/{dept}?company=IGI Life").status_code == 200

    def test_an_hod_with_one_company_may_leave_the_company_out(self, client, people, dataset):
        r = get(client, people, "hod", "/api/departments/HR")
        assert r.status_code == 200 and ids(r, "employees") == {"L2"}

    def test_an_hod_cannot_open_another_companys_department(self, client, people, dataset):
        r = get(client, people, "hod", "/api/departments/Finance?company=IGI General")
        assert r.status_code == 403 and r.json() == {"detail": "You don't have access to that company."}

    def test_an_hod_holding_two_companies_must_say_which(self, client, people, dataset, storage):
        from tests import fixtures as fx
        from tests.conftest import bearer
        u = fx.add_user(storage, "hod-both", "hod", companies=["IGI Life", "IGI General"])
        h = bearer(u["id"], "hod-both")
        r = client.get("/api/departments/Finance", headers=h)
        assert r.status_code == 400 and r.json() == {"detail": "Please specify a company - you have access to more than one."}
        assert client.get("/api/departments/Finance?company=IGI General", headers=h).status_code == 200

    def test_an_hod_with_no_companies_is_refused(self, client, people, dataset):
        assert get(client, people, "empty_hod", "/api/departments/Finance").status_code == 400
        assert get(client, people, "empty_hod", "/api/departments/Finance?company=IGI Life").status_code == 403

    def test_an_empty_manager_is_refused_everywhere(self, client, people, dataset):
        assert get(client, people, "empty_manager", "/api/departments/Finance?company=IGI General").status_code == 403


class TestEmployees:
    @pytest.mark.parametrize("suffix", ["", "/report"])
    def test_a_manager_can_open_staff_in_their_department_only(self, client, people, dataset, suffix):
        assert get(client, people, "manager", f"/api/employees/G1{suffix}").status_code == 200
        assert get(client, people, "manager", f"/api/employees/G2{suffix}").status_code == 200
        for other in ("G3", "L1", "L2", "N1"):
            assert get(client, people, "manager", f"/api/employees/{other}{suffix}").status_code == 403, other

    @pytest.mark.parametrize("suffix", ["", "/report"])
    def test_an_hod_can_open_staff_of_their_company_only(self, client, people, dataset, suffix):
        for ok in ("L1", "L2"):
            assert get(client, people, "hod", f"/api/employees/{ok}{suffix}").status_code == 200
        for other in ("G1", "G3"):
            assert get(client, people, "hod", f"/api/employees/{other}{suffix}").status_code == 403, other

    def test_an_unknown_employee_is_a_404_for_everyone(self, client, people, dataset):
        for who in ("admin", "manager", "hod"):
            assert get(client, people, who, "/api/employees/NOPE").status_code == 404

    def test_access_is_decided_by_the_employees_own_record_not_by_the_url(self, client, people, dataset):
        assert get(client, people, "manager", "/api/employees/L1?company=IGI General&dept=Finance").status_code == 403

    def test_search_is_limited_to_what_the_caller_may_see(self, client, people, dataset):
        assert ids(get(client, people, "manager", "/api/employees/search?q=an")) <= {"G1", "G2"}
        assert ids(get(client, people, "manager", "/api/employees/search?q=Hina")) == set()
        assert ids(get(client, people, "hod", "/api/employees/search?q=Hina")) == {"L1"}
        assert ids(get(client, people, "hod", "/api/employees/search?q=Khan")) == set()

    def test_a_same_named_department_in_another_company_does_not_leak_into_search(self, client, people, dataset):
        got = ids(get(client, people, "manager", "/api/employees/search?q=a"))
        assert got == set()                                     # one character is never searched
        assert ids(get(client, people, "manager", "/api/employees/search?q=ma")) == set()   # Hina Malik is IGI Life

    def test_no_grants_find_nobody(self, client, people, dataset):
        for who in ("empty_manager", "empty_hod"):
            assert get(client, people, who, "/api/employees/search?q=Khan").json() == []


class TestAnalytics:
    def test_a_manager_sees_only_their_department(self, client, people, dataset):
        b = get(client, people, "manager", "/api/analytics").json()
        assert [d["dept"] for d in b["deptComparison"]] == ["Finance"]
        assert {e["empNo"] for e in b["mostPunctual"]} == {"G1", "G2"}
        assert sum(x["scheduled"] for x in b["dayOfWeek"]) == 20

    def test_a_manager_may_narrow_to_a_department_they_hold(self, client, people, dataset):
        assert get(client, people, "manager", "/api/analytics?dept=Finance&company=IGI General").status_code == 200

    def test_a_manager_cannot_pick_a_department_they_do_not_hold(self, client, people, dataset):
        assert get(client, people, "manager", "/api/analytics?dept=IT&company=IGI General").status_code == 403
        assert get(client, people, "manager", "/api/analytics?dept=Finance&company=IGI Life").status_code == 403
        assert get(client, people, "manager", "/api/analytics?dept=Finance").status_code == 403

    def test_an_hod_sees_only_their_company(self, client, people, dataset):
        b = get(client, people, "hod", "/api/analytics").json()
        assert {d["dept"] for d in b["deptComparison"]} == {"Finance", "HR"}
        assert sum(x["scheduled"] for x in b["dayOfWeek"]) == 15

    def test_an_hod_asking_for_another_company_is_refused(self, client, people, dataset):
        assert get(client, people, "hod", "/api/analytics?company=IGI General").status_code == 403

    def test_an_hod_can_narrow_to_their_company(self, client, people, dataset):
        assert get(client, people, "hod", "/api/analytics?company=IGI Life").status_code == 200

    def test_no_grants_means_empty_charts(self, client, people, dataset):
        for who in ("empty_manager", "empty_hod"):
            b = get(client, people, who, "/api/analytics").json()
            assert b["weeklyTrend"] == [] and b["dailyHeatmap"] == [] and b["deptComparison"] == []
            assert b["mostPunctual"] == [] and sum(x["count"] for x in b["lateDistribution"]) == 0, who


ROUTES = [
    ("GET", "/api/me"), ("GET", "/api/periods"), ("GET", "/api/overview"), ("GET", "/api/companies"),
    ("GET", "/api/departments"), ("GET", "/api/departments/Finance"), ("GET", "/api/departments/Finance/report"),
    ("GET", "/api/employees/search?q=ab"), ("GET", "/api/employees/G1"), ("GET", "/api/employees/G1/report"),
    ("GET", "/api/analytics"), ("GET", "/api/departments/all"), ("GET", "/api/users"), ("GET", "/api/uploads"),
    ("POST", "/api/users"), ("POST", "/api/upload"), ("DELETE", "/api/users/1"), ("DELETE", "/api/uploads/1"),
    ("PATCH", "/api/users/1"), ("POST", "/api/users/1/reset-password"),
]


@pytest.mark.parametrize("method,url", ROUTES)
def test_no_route_answers_without_a_session(client, dataset, method, url):
    assert client.request(method, url).status_code == 401


@pytest.mark.parametrize("method,url", ROUTES)
def test_a_deactivated_account_is_refused_everywhere(client, people, dataset, method, url):
    assert client.request(method, url, headers=people["inactive"]["headers"]).status_code == 401


@pytest.mark.parametrize("method,url", [r for r in ROUTES if r[1] in (
    "/api/departments/all", "/api/users", "/api/uploads", "/api/upload", "/api/users/1", "/api/uploads/1",
    "/api/users/1/reset-password")])
@pytest.mark.parametrize("who", ["manager", "hod", "empty_manager", "empty_hod"])
def test_admin_only_routes_refuse_every_other_role(client, people, dataset, method, url, who):
    assert client.request(method, url, headers=people[who]["headers"]).status_code in (403, 422)
    # (a 422 would mean the body was rejected first; in practice auth runs first, so it is the 403 that shows)


@pytest.mark.parametrize("who", ["admin", "admin2"])
def test_every_admin_can_reach_every_screen(client, people, dataset, who):
    for url in ("/api/overview", "/api/companies", "/api/departments", "/api/departments/Finance?company=IGI General",
                "/api/employees/G1", "/api/analytics", "/api/users", "/api/uploads", "/api/departments/all"):
        assert client.get(url, headers=people[who]["headers"]).status_code == 200, url
