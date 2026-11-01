"""The result cache, the data version that keys it, and the guarantees the dashboards need from both."""
import threading
import time

import pytest

from app.core.cache import ResultCache
from app.services.data_version import DataVersion
from tests import fixtures as fx
from tests.conftest import bearer


class TestResultCache:
    def test_a_second_ask_is_served_without_computing_again(self):
        cache, calls = ResultCache(), []
        compute = lambda: calls.append(1) or "answer"
        assert cache.get_or_compute("k", compute) == "answer" and cache.get_or_compute("k", compute) == "answer"
        assert len(calls) == 1

    def test_different_keys_do_not_share_answers(self):
        cache = ResultCache()
        assert cache.get_or_compute(("a", 1), lambda: "x") == "x" and cache.get_or_compute(("a", 2), lambda: "y") == "y"

    def test_a_none_answer_is_cached_too(self):
        cache, calls = ResultCache(), []
        cache.get_or_compute("k", lambda: calls.append(1))
        cache.get_or_compute("k", lambda: calls.append(1))
        assert len(calls) == 1

    def test_an_entry_expires_after_the_ttl(self):
        clock, calls = [0.0], []
        cache = ResultCache(ttl_seconds=10, now=lambda: clock[0])
        cache.get_or_compute("k", lambda: calls.append(1))
        clock[0] = 9.9
        cache.get_or_compute("k", lambda: calls.append(1))
        clock[0] = 10.0
        cache.get_or_compute("k", lambda: calls.append(1))
        assert len(calls) == 2

    def test_the_least_recently_used_entry_is_dropped_first(self):
        cache = ResultCache(max_entries=2)
        cache.get_or_compute("a", lambda: 1)
        cache.get_or_compute("b", lambda: 2)
        cache.get_or_compute("a", lambda: 1)          # touch a, so b is now the oldest
        cache.get_or_compute("c", lambda: 3)
        calls = []
        cache.get_or_compute("a", lambda: calls.append("a"))
        cache.get_or_compute("b", lambda: calls.append("b"))
        assert calls == ["b"] and len(cache) == 2

    def test_a_failed_computation_is_not_cached_and_does_not_block_a_retry(self):
        cache = ResultCache()
        with pytest.raises(RuntimeError):
            cache.get_or_compute("k", lambda: (_ for _ in ()).throw(RuntimeError("db down")))
        assert cache.get_or_compute("k", lambda: "recovered") == "recovered"

    def test_clear_forgets_everything(self):
        cache = ResultCache()
        cache.get_or_compute("k", lambda: 1)
        cache.clear()
        assert len(cache) == 0

    def test_many_simultaneous_askers_trigger_one_computation(self):
        cache, calls, results = ResultCache(), [], []

        def slow():
            calls.append(1)
            time.sleep(0.2)
            return "answer"

        def ask():
            results.append(cache.get_or_compute("k", slow))

        threads = [threading.Thread(target=ask) for _ in range(25)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        assert len(calls) == 1 and results == ["answer"] * 25

    def test_a_failure_reaches_the_waiting_askers_who_then_retry_themselves(self):
        cache, attempts = ResultCache(), []

        def flaky():
            attempts.append(1)
            time.sleep(0.1)
            if len(attempts) == 1:
                raise RuntimeError("first try fails")
            return "ok"

        outcomes = []

        def ask():
            try:
                outcomes.append(cache.get_or_compute("k", flaky))
            except RuntimeError:
                outcomes.append("error")

        threads = [threading.Thread(target=ask) for _ in range(4)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        assert outcomes.count("error") == 1 and outcomes.count("ok") == 3


class TestDataVersion:
    def test_it_is_zero_for_an_empty_database(self, container, storage):
        assert DataVersion(container.uow_factory).current() == (0, 0)

    def test_it_changes_when_an_upload_is_added_and_when_one_is_removed(self, container, storage):
        v = DataVersion(container.uow_factory, refresh_seconds=0)
        with container.uow_factory() as uow:
            first = uow.uploads.create("a.xlsx", "2026-10-01T00:00:00", None, None, 0, 0)
        after_one = v.current()
        with container.uow_factory() as uow:
            uow.uploads.create("b.xlsx", "2026-10-02T00:00:00", None, None, 0, 0)
        after_two = v.current()
        with container.uow_factory() as uow:
            uow.uploads.delete(first)
        after_delete = v.current()
        assert len({after_one, after_two, after_delete}) == 3 and after_two[1] == 2 and after_delete[1] == 1

    def test_the_value_is_remembered_between_refreshes(self, container, storage):
        clock = [0.0]
        v = DataVersion(container.uow_factory, refresh_seconds=2.0, now=lambda: clock[0])
        before = v.current()
        with container.uow_factory() as uow:
            uow.uploads.create("a.xlsx", "2026-10-01T00:00:00", None, None, 0, 0)
        assert v.current() == before                  # still inside the refresh window
        clock[0] = 2.0
        assert v.current() != before

    def test_bump_reads_again_at_once(self, container, storage):
        v = DataVersion(container.uow_factory, refresh_seconds=3600)
        before = v.current()
        with container.uow_factory() as uow:
            uow.uploads.create("a.xlsx", "2026-10-01T00:00:00", None, None, 0, 0)
        v.bump()
        assert v.current() != before


def count_queries(container, monkeypatch):
    """How many SQL statements the application runs from now on."""
    counter = []
    from app.core.database import Connection
    original = Connection.query

    def counting(self, *a, **k):
        counter.append(a[0])
        return original(self, *a, **k)
    monkeypatch.setattr(Connection, "query", counting)
    return counter


class TestDashboardsUseTheCache:
    def test_the_second_overview_does_not_touch_the_attendance_table(self, client, people, dataset, container, monkeypatch):
        h = people["admin"]["headers"]
        first = client.get("/api/overview?days=30", headers=h).json()
        queries = count_queries(container, monkeypatch)
        second = client.get("/api/overview?days=30", headers=h).json()
        assert first == second
        assert not [q for q in queries if "FROM attendance" in q]

    def test_the_second_analytics_page_does_not_touch_the_attendance_table(self, client, people, dataset, container, monkeypatch):
        h = people["admin"]["headers"]
        first = client.get("/api/analytics?days=90", headers=h).json()
        queries = count_queries(container, monkeypatch)
        assert client.get("/api/analytics?days=90", headers=h).json() == first
        assert not [q for q in queries if "FROM attendance" in q]

    def test_employee_pages_of_one_department_share_the_peer_scores(self, client, people, dataset, container, monkeypatch):
        h = people["admin"]["headers"]
        client.get("/api/employees/G1?days=30", headers=h)
        queries = count_queries(container, monkeypatch)
        client.get("/api/employees/G2?days=30", headers=h)          # same department and company
        aggregates = [q for q in queries if "GROUP BY e.emp_no" in q]
        assert aggregates == []

    def test_a_different_window_is_a_different_answer(self, client, people, dataset):
        h = people["admin"]["headers"]
        a = client.get("/api/overview?days=30", headers=h).json()
        b = client.get("/api/overview?days=7", headers=h).json()
        assert a["windowDays"] == 30 and b["windowDays"] == 7 and a != b

    def test_different_company_filters_do_not_leak_into_each_other(self, client, people, dataset):
        h = people["admin"]["headers"]
        everyone = client.get("/api/overview?days=30", headers=h).json()
        life = client.get("/api/overview?days=30&company=IGI Life", headers=h).json()
        general = client.get("/api/overview?days=30&company=IGI General", headers=h).json()
        assert life["kpis"]["totalEmployees"] + general["kpis"]["totalEmployees"] <= everyone["kpis"]["totalEmployees"]
        assert life["company"] == "IGI Life" and general["company"] == "IGI General" and life != general


class TestTheCacheNeverBypassesAccessControl:
    """Warm the cache as an admin, then ask as someone who must not see it."""

    def test_a_manager_cannot_read_a_department_an_admin_just_opened(self, client, people, dataset):
        client.get("/api/departments/Finance?days=30&company=IGI Life", headers=people["admin"]["headers"])
        r = client.get("/api/departments/Finance?days=30&company=IGI Life", headers=people["manager"]["headers"])
        assert r.status_code == 403

    def test_a_manager_cannot_read_an_employee_an_admin_just_opened(self, client, people, dataset):
        client.get("/api/employees/L1?days=30", headers=people["admin"]["headers"])
        assert client.get("/api/employees/L1?days=30", headers=people["manager"]["headers"]).status_code == 403

    def test_a_manager_overview_is_their_own_scope_not_the_admins(self, client, people, dataset):
        admin = client.get("/api/overview?days=30", headers=people["admin"]["headers"]).json()
        manager = client.get("/api/overview?days=30", headers=people["manager"]["headers"]).json()
        assert manager["kpis"]["totalEmployees"] < admin["kpis"]["totalEmployees"]
        assert {d["dept"] for d in manager["departments"]} == {"Finance"}

    def test_a_manager_analytics_is_their_own_scope_not_the_admins(self, client, people, dataset):
        client.get("/api/analytics?days=90", headers=people["admin"]["headers"])
        manager = client.get("/api/analytics?days=90", headers=people["manager"]["headers"]).json()
        names = {e["name"] for e in manager["mostPunctual"] + manager["needsAttention"]}
        admin_names = {e["name"] for e in client.get("/api/analytics?days=90", headers=people["admin"]["headers"]).json()["mostPunctual"]}
        assert all(e["dept"] == "Finance" for e in manager["mostPunctual"] + manager["needsAttention"])
        assert names is not None and admin_names is not None

    def test_a_manager_without_grants_still_sees_nothing_after_an_admin_warmed_the_cache(self, client, people, dataset):
        client.get("/api/overview?days=30", headers=people["admin"]["headers"])
        r = client.get("/api/overview?days=30", headers=people["empty_manager"]["headers"]).json()
        assert r["kpis"]["totalEmployees"] == 0


class TestUploadsRefreshTheDashboards:
    def test_a_new_upload_is_visible_straight_away(self, client, people, dataset, container):
        h = people["admin"]["headers"]
        before = client.get("/api/overview?days=30", headers=h).json()["kpis"]["totalEmployees"]
        # a new upload batch plus a new employee, the way an import records them
        with container.uow_factory() as uow:
            batch = uow.uploads.create("new.xlsx", "2026-10-26T00:00:00", None, None, 1, 1)
            uow.employees.upsert_many([("ZZ1", "Zed Newcomer", "Finance", "G1", "Active", "IGI General")])
            uow.attendance.upsert_many([("ZZ1", "2026-10-20", "Tuesday", "DAY", "09:00", "17:30", "09:00:00", "17:30:00", 0, 0, 0, "P", "")], batch)
        container.data_version.bump()
        after = client.get("/api/overview?days=30", headers=h).json()["kpis"]["totalEmployees"]
        assert after == before + 1

    def test_deleting_an_upload_is_visible_straight_away(self, client, people, container, storage, today):
        h = people["admin"]["headers"]
        fx.seed_dataset(storage, today)
        with container.uow_factory() as uow:
            batch = uow.uploads.create("x.xlsx", "2026-10-26T00:00:00", None, None, 1, 1)
            uow.employees.upsert_many([("ZZ2", "Zed Temporary", "Finance", "G1", "Active", "IGI General")])
            uow.attendance.upsert_many([("ZZ2", "2026-10-20", "Tuesday", "DAY", "09:00", "17:30", "09:00:00", "17:30:00", 0, 0, 0, "P", "")], batch)
        container.data_version.bump()
        with_it = client.get("/api/overview?days=30", headers=h).json()["kpis"]["totalEmployees"]
        assert client.delete(f"/api/uploads/{batch}", headers=h).status_code == 200
        assert client.get("/api/overview?days=30", headers=h).json()["kpis"]["totalEmployees"] == with_it - 1

    def test_the_real_upload_endpoint_makes_new_data_appear(self, client, people, today, container):
        h = people["admin"]["headers"]
        assert client.get("/api/overview?days=30", headers=h).json()["kpis"]["totalEmployees"] == 0
        r = fx.upload(client, h, [fx.row("1001", "Ali Khan", date="2026-10-20"), fx.row("1002", "Sara Ahmed", date="2026-10-20")])
        assert r.status_code == 200, r.text
        assert client.get("/api/overview?days=30", headers=h).json()["kpis"]["totalEmployees"] == 2
