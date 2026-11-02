"""Behaviour the services own that the other suites reach only indirectly."""
import pytest

from app.exceptions import AppError, BadRequestError
from app.repositories.users import UserRepository
from tests import fixtures as fx
from tests.conftest import PASSWORD


class TestEmployeeWithoutACompany:
    """N1 (Ops) has no company at all. Their page is judged against the company-less people of their department."""

    def test_an_admin_can_open_them_and_gets_their_score(self, client, people, dataset):
        r = client.get("/api/employees/N1?days=30", headers=people["admin"]["headers"])
        assert r.status_code == 200
        body = r.json()
        assert body["name"] == "Zed Nocompany" and body["stats"]["scheduled"] == 5 and body["stats"]["punctual"] is True

    def test_their_peers_are_only_the_other_company_less_people_of_their_department(self, client, people, storage, dataset, today):
        fx.add_employee(storage, "N2", "Other Nocompany", "Ops", company=None)
        fx.add_day(storage, "N2", fx.day_iso(today, 1), "L", late=30)
        fx.add_employee(storage, "G9", "Has Company", "Ops", company="IGI General")
        fx.add_day(storage, "G9", fx.day_iso(today, 1), "L", late=30)
        a = client.get("/api/employees/N1?days=30", headers=people["admin"]["headers"]).json()["stats"]
        # two company-less people (N1, N2) are ranked against each other; G9 is not in the group
        assert a["anomalyScore"] < 0

    def test_a_manager_granted_that_department_with_no_company_can_open_them(self, client, storage, dataset):
        from tests.conftest import bearer
        m = fx.add_user(storage, "ops-mgr", "manager", departments=[("", "Ops")])
        assert client.get("/api/employees/N1?days=30", headers=bearer(m["id"], "ops-mgr")).status_code == 200

    def test_their_report_can_be_downloaded(self, client, people, dataset):
        r = client.get("/api/employees/N1/report?days=30", headers=people["admin"]["headers"])
        assert r.status_code == 200 and r.content.startswith(b"%PDF")


class TestDepartmentListForAnHod:
    def test_asking_for_a_company_they_do_not_hold_is_refused(self, client, people, dataset):
        r = client.get("/api/departments?company=IGI General", headers=people["hod"]["headers"])
        assert r.status_code == 403 and r.json() == {"detail": "You don't have access to that company."}

    def test_asking_for_their_own_company_narrows_the_list(self, client, people, dataset):
        r = client.get("/api/departments?company=IGI Life", headers=people["hod"]["headers"])
        assert r.status_code == 200 and {d["dept"] for d in r.json()} == {"Finance", "HR"}


class TestRenamingAUser:
    def test_a_blank_display_name_is_refused_and_nothing_changes(self, client, people):
        h = people["admin"]["headers"]
        uid = people["manager"]["id"]
        r = client.patch(f"/api/users/{uid}", json={"name": "   ", "active": False}, headers=h)
        assert r.status_code == 400 and r.json() == {"detail": "Display name can't be blank"}
        after = next(u for u in client.get("/api/users", headers=h).json() if u["id"] == uid)
        assert after["name"] == "Mina Finance" and after["active"] is True      # the whole update was refused

    def test_a_name_is_trimmed(self, client, people):
        r = client.patch(f"/api/users/{people['manager']['id']}", json={"name": "  New Name  "},
                         headers=people["admin"]["headers"])
        assert r.json()["name"] == "New Name"


class TestUserRepository:
    def test_only_the_three_editable_columns_can_be_set(self, storage):
        u = fx.add_user(storage, "m")
        with storage.connection() as conn:
            repo = UserRepository(conn)
            with pytest.raises(ValueError, match="Cannot update user columns"):
                repo.update(u["id"], password_hash="x")
            with pytest.raises(ValueError):
                repo.update(u["id"], **{"name = 'x', role": "admin"})       # a column name is never taken from input

    def test_an_empty_update_does_nothing(self, storage):
        u = fx.add_user(storage, "m")
        with storage.connection() as conn:
            UserRepository(conn).update(u["id"])
            assert UserRepository(conn).get(u["id"])["username"] == "m"

    def test_all_grants_are_loaded_in_one_go_and_keyed_by_user(self, storage):
        a = fx.add_user(storage, "a", "manager", departments=[("X", "1"), ("X", "2")])
        b = fx.add_user(storage, "b", "hod", companies=["Y", "Z"])
        with storage.connection() as conn:
            repo = UserRepository(conn)
            departments, companies = repo.all_department_grants(), repo.all_company_grants()
        assert [(g.company, g.dept) for g in departments[a["id"]]] == [("X", "1"), ("X", "2")]
        assert companies[b["id"]] == ["Y", "Z"] and b["id"] not in departments


class TestListUsers:
    def test_each_account_carries_its_own_grants(self, client, people):
        users = {u["username"]: u for u in client.get("/api/users", headers=people["admin"]["headers"]).json()}
        assert users["mgr-fin"]["departments"] == [{"company": "IGI General", "dept": "Finance"}]
        assert users["hod-life"]["companies"] == ["IGI Life"]
        assert users["hr-admin"]["departments"] == [] and users["hr-admin"]["companies"] == []

    def test_the_list_costs_the_same_number_of_queries_however_many_accounts_there_are(self, container, storage):
        """No query per user: grants are fetched for everyone at once."""
        for i in range(25):
            fx.add_user(storage, f"u{i}", "manager", departments=[("A", f"d{i}")])
        executed = []
        import psycopg2.extensions as ext

        class Counting(ext.cursor):
            def execute(self, query, vars=None):
                executed.append(query)
                return super().execute(query, vars)

        with storage.connection() as conn:
            conn.raw.cursor_factory = Counting
            from app.repositories.users import UserRepository as R
            from app.services.users import UserService
            service = UserService(lambda: type("U", (), {"__enter__": lambda s: type("X", (), {"users": R(conn)})(),
                                                          "__exit__": lambda s, *a: None})(),
                                  container.hasher, container.clock, container.audit)
            out = service.list_users()
        assert len(out) == 25 and len(executed) <= 3


class TestUploadService:
    def test_the_size_limit_comes_from_the_settings(self, container):
        assert container.uploads.max_bytes == 25 * 1024 * 1024

    @pytest.mark.parametrize("name", ["a.xlsx", "A.XLSX", "report.xlsm", "x.y.xlsx"])
    def test_spreadsheet_names_are_accepted(self, container, name):
        container.uploads.validate_filename(name)

    @pytest.mark.parametrize("name", ["a.xls", "a.csv", "a.xlsx.exe", "xlsx", "", None])
    def test_anything_else_is_refused(self, container, name):
        with pytest.raises(BadRequestError, match="Please upload an .xlsx export"):
            container.uploads.validate_filename(name)

    def test_the_size_check_is_inclusive_of_the_limit(self, container):
        container.uploads.validate_size(container.uploads.max_bytes)
        with pytest.raises(BadRequestError, match="max 25MB"):
            container.uploads.validate_size(container.uploads.max_bytes + 1)

    def test_a_file_too_big_is_refused_before_any_work_is_done(self, container, storage):
        with pytest.raises(BadRequestError):
            container.uploads.import_export(None, b"x" * (container.uploads.max_bytes + 1), "big.xlsx")
        with storage.connection() as conn:
            assert conn.query_one("SELECT COUNT(*) AS n FROM upload_batches")["n"] == 0


class TestPaginationOfSearch:
    def test_search_is_capped_at_fifteen_results(self, client, people, storage):
        for i in range(30):
            fx.add_employee(storage, f"S{i:02d}", f"Searchable {i:02d}", "IT")
        r = client.get("/api/employees/search?q=Searchable", headers=people["admin"]["headers"])
        assert len(r.json()) == 15 and [e["name"] for e in r.json()] == sorted(e["name"] for e in r.json())
