"""User management: /api/users (admin only)."""
import pytest

from tests.conftest import PASSWORD

GENERAL_FIN = {"company": "IGI General", "dept": "Finance"}


@pytest.fixture
def h(people):
    return people["admin"]["headers"]


def new_user(client, h, **over):
    body = {"username": "newbie", "name": "New Bie", "password": "long-enough-pw", "role": "manager", "departments": [GENERAL_FIN]}
    body.update(over)
    return client.post("/api/users", json=body, headers=h)


class TestList:
    def test_lists_every_account_by_username_with_grants_and_no_secrets(self, client, people, h):
        body = client.get("/api/users", headers=h).json()
        assert [u["username"] for u in body] == sorted(u["username"] for u in body) and len(body) == 7
        mgr = [u for u in body if u["username"] == "mgr-fin"][0]
        assert mgr["role"] == "manager" and mgr["active"] is True and mgr["departments"] == [GENERAL_FIN]
        hod = [u for u in body if u["username"] == "hod-life"][0]
        assert hod["companies"] == ["IGI Life"] and hod["departments"] == []
        assert set(mgr) == {"id", "username", "name", "role", "active", "createdAt", "departments", "companies"}
        assert "password" not in client.get("/api/users", headers=h).text

    def test_inactive_accounts_are_listed_as_inactive(self, client, people, h):
        gone = [u for u in client.get("/api/users", headers=h).json() if u["username"] == "gone"][0]
        assert gone["active"] is False

    @pytest.mark.parametrize("who", ["manager", "hod"])
    def test_admin_only(self, client, people, who):
        assert client.get("/api/users", headers=people[who]["headers"]).status_code == 403

    def test_needs_a_session(self, client):
        assert client.get("/api/users").status_code == 401


class TestCreate:
    def test_a_manager_with_department_grants(self, client, people, h):
        r = new_user(client, h, departments=[GENERAL_FIN, {"company": "IGI Life", "dept": "HR"}])
        assert r.status_code == 200
        b = r.json()
        assert (b["username"], b["name"], b["role"], b["active"]) == ("newbie", "New Bie", "manager", True)
        assert b["departments"] == [GENERAL_FIN, {"company": "IGI Life", "dept": "HR"}] and b["companies"] == []
        assert b["id"] > 0 and b["createdAt"]

    def test_an_hod_with_company_grants(self, client, people, h):
        b = new_user(client, h, role="hod", companies=["IGI Life", "IGI General"], departments=[GENERAL_FIN]).json()
        assert b["companies"] == ["IGI General", "IGI Life"] and b["departments"] == []

    def test_an_admin_keeps_no_grants(self, client, people, h):
        b = new_user(client, h, role="admin", departments=[GENERAL_FIN], companies=["IGI Life"]).json()
        assert b["departments"] == [] and b["companies"] == []

    def test_a_manager_ignores_company_grants(self, client, people, h):
        b = new_user(client, h, companies=["IGI Life"]).json()
        assert b["companies"] == []

    def test_the_new_account_can_sign_in_straight_away(self, client, people, h):
        new_user(client, h)
        r = client.post("/api/auth/login", json={"username": "newbie", "password": "long-enough-pw"})
        assert r.status_code == 200

    def test_the_password_is_stored_hashed(self, client, people, h, storage):
        new_user(client, h)
        with storage.connection() as conn:
            stored = conn.execute("SELECT password_hash FROM users WHERE username='newbie'").fetchone()["password_hash"]
        assert stored != "long-enough-pw" and stored.startswith("$2")

    def test_a_manager_without_grants_is_allowed_and_sees_nothing(self, client, people, h):
        b = new_user(client, h, departments=[]).json()
        assert b["departments"] == []

    def test_duplicate_grants_collapse(self, client, people, h):
        assert new_user(client, h, departments=[GENERAL_FIN, GENERAL_FIN]).json()["departments"] == [GENERAL_FIN]

    def test_a_blank_company_is_stored_as_empty_text(self, client, people, h):
        b = new_user(client, h, departments=[{"company": "", "dept": "Ops"}]).json()
        assert b["departments"] == [{"company": "", "dept": "Ops"}]

    def test_a_taken_username_is_a_409(self, client, people, h):
        r = new_user(client, h, username="hr-admin")
        assert r.status_code == 409 and r.json() == {"detail": "That username is already taken"}

    def test_usernames_differing_only_in_case_are_distinct(self, client, people, h):
        assert new_user(client, h, username="HR-ADMIN").status_code == 200

    @pytest.mark.parametrize("role", ["", "root", "Admin", "superuser", "viewer"])
    def test_an_unknown_role_is_a_400(self, client, people, h, role):
        r = new_user(client, h, role=role)
        assert r.status_code == 400 and r.json() == {"detail": "role must be 'admin', 'hod', or 'manager'"}

    @pytest.mark.parametrize("pw", ["", "short", "1234567"])
    def test_a_password_under_eight_characters_is_a_400(self, client, people, h, pw):
        r = new_user(client, h, password=pw)
        assert r.status_code == 400 and r.json() == {"detail": "Password must be at least 8 characters"}

    def test_exactly_eight_characters_is_enough(self, client, people, h):
        assert new_user(client, h, password="12345678").status_code == 200

    @pytest.mark.parametrize("missing", ["username", "name", "password", "role"])
    def test_a_missing_field_is_a_422(self, client, people, h, missing):
        body = {"username": "n", "name": "N", "password": "long-enough-pw", "role": "admin"}
        body.pop(missing)
        assert client.post("/api/users", json=body, headers=h).status_code == 422

    def test_nothing_is_created_when_validation_fails(self, client, people, h, storage):
        new_user(client, h, role="bad")
        new_user(client, h, password="x")
        with storage.connection() as conn:
            assert conn.execute("SELECT COUNT(*) AS n FROM users WHERE username='newbie'").fetchone()["n"] == 0

    @pytest.mark.parametrize("who", ["manager", "hod"])
    def test_admin_only(self, client, people, who):
        assert new_user(client, people[who]["headers"]).status_code == 403

    def test_needs_a_session(self, client):
        assert new_user(client, {}).status_code == 401


class TestUpdate:
    def url(self, people, who="manager"):
        return f"/api/users/{people[who]['id']}"

    def test_rename(self, client, people, h):
        r = client.patch(self.url(people), json={"name": "Renamed"}, headers=h)
        assert r.status_code == 200 and r.json()["name"] == "Renamed" and r.json()["departments"] == [GENERAL_FIN]

    def test_an_empty_body_changes_nothing(self, client, people, h):
        before = client.get("/api/users", headers=h).json()
        assert client.patch(self.url(people), json={}, headers=h).status_code == 200
        assert client.get("/api/users", headers=h).json() == before

    def test_replacing_the_department_grants(self, client, people, h):
        r = client.patch(self.url(people), json={"departments": [{"company": "IGI Life", "dept": "HR"}]}, headers=h)
        assert r.json()["departments"] == [{"company": "IGI Life", "dept": "HR"}]

    def test_an_empty_list_revokes_everything(self, client, people, h):
        assert client.patch(self.url(people), json={"departments": []}, headers=h).json()["departments"] == []

    def test_leaving_the_list_out_keeps_it(self, client, people, h):
        assert client.patch(self.url(people), json={"name": "X"}, headers=h).json()["departments"] == [GENERAL_FIN]

    def test_replacing_company_grants(self, client, people, h):
        r = client.patch(self.url(people, "hod"), json={"companies": ["IGI General"]}, headers=h)
        assert r.json()["companies"] == ["IGI General"]

    def test_deactivate_and_reactivate(self, client, people, h):
        assert client.patch(self.url(people), json={"active": False}, headers=h).json()["active"] is False
        assert client.post("/api/auth/login", json={"username": "mgr-fin", "password": PASSWORD}).status_code == 401
        assert client.patch(self.url(people), json={"active": True}, headers=h).json()["active"] is True
        assert client.post("/api/auth/login", json={"username": "mgr-fin", "password": PASSWORD}).status_code == 200

    def test_manager_to_hod_drops_department_grants_and_takes_company_grants(self, client, people, h):
        b = client.patch(self.url(people), json={"role": "hod", "companies": ["IGI Life"]}, headers=h).json()
        assert b["role"] == "hod" and b["departments"] == [] and b["companies"] == ["IGI Life"]

    def test_hod_to_manager_drops_company_grants(self, client, people, h):
        b = client.patch(self.url(people, "hod"), json={"role": "manager", "departments": [GENERAL_FIN]}, headers=h).json()
        assert b["role"] == "manager" and b["companies"] == [] and b["departments"] == [GENERAL_FIN]

    def test_promoting_to_admin_clears_all_grants(self, client, people, h):
        b = client.patch(self.url(people), json={"role": "admin"}, headers=h).json()
        assert b["role"] == "admin" and b["departments"] == [] and b["companies"] == []

    def test_changing_role_without_new_grants_leaves_the_new_role_with_none(self, client, people, h):
        b = client.patch(self.url(people), json={"role": "hod"}, headers=h).json()
        assert b["companies"] == [] and b["departments"] == []

    def test_grants_for_the_wrong_role_are_ignored(self, client, people, h):
        b = client.patch(self.url(people), json={"companies": ["IGI Life"]}, headers=h).json()
        assert b["companies"] == [] and b["departments"] == [GENERAL_FIN]

    def test_an_unknown_role_is_a_400_and_changes_nothing(self, client, people, h):
        r = client.patch(self.url(people), json={"role": "root", "name": "Changed"}, headers=h)
        assert r.status_code == 400
        assert [u for u in client.get("/api/users", headers=h).json() if u["username"] == "mgr-fin"][0]["name"] == "Mina Finance"

    def test_unknown_user_is_a_404(self, client, people, h):
        r = client.patch("/api/users/9999", json={"name": "x"}, headers=h)
        assert r.status_code == 404 and r.json() == {"detail": "User not found"}

    def test_you_cannot_deactivate_yourself(self, client, people, h):
        r = client.patch(self.url(people, "admin"), json={"active": False}, headers=h)
        assert r.status_code == 400 and r.json() == {"detail": "You can't deactivate your own account"}

    def test_you_cannot_demote_yourself(self, client, people, h):
        r = client.patch(self.url(people, "admin"), json={"role": "manager"}, headers=h)
        assert r.status_code == 400 and "demote" in r.json()["detail"]

    def test_you_can_stay_admin_and_rename_yourself(self, client, people, h):
        assert client.patch(self.url(people, "admin"), json={"role": "admin", "name": "Boss"}, headers=h).status_code == 200

    def test_another_admin_can_demote_an_admin(self, client, people, h):
        assert client.patch(self.url(people, "admin2"), json={"role": "manager"}, headers=h).json()["role"] == "manager"

    def test_a_non_numeric_id_is_a_422(self, client, people, h):
        assert client.patch("/api/users/abc", json={}, headers=h).status_code == 422

    @pytest.mark.parametrize("who", ["manager", "hod"])
    def test_admin_only(self, client, people, who):
        assert client.patch(self.url(people), json={"name": "x"}, headers=people[who]["headers"]).status_code == 403

    def test_needs_a_session(self, client, people):
        assert client.patch(self.url(people), json={}).status_code == 401


class TestResetPassword:
    def test_the_new_password_works_and_the_old_one_does_not(self, client, people, h):
        r = client.post(f"/api/users/{people['manager']['id']}/reset-password", json={"password": "brand-new-pass"}, headers=h)
        assert r.status_code == 200 and r.json() == {"ok": True}
        assert client.post("/api/auth/login", json={"username": "mgr-fin", "password": "brand-new-pass"}).status_code == 200
        assert client.post("/api/auth/login", json={"username": "mgr-fin", "password": PASSWORD}).status_code == 401

    def test_an_admin_can_reset_their_own(self, client, people, h):
        assert client.post(f"/api/users/{people['admin']['id']}/reset-password", json={"password": "another-pass1"}, headers=h).status_code == 200

    def test_short_passwords_are_refused(self, client, people, h):
        r = client.post(f"/api/users/{people['manager']['id']}/reset-password", json={"password": "short"}, headers=h)
        assert r.status_code == 400 and r.json() == {"detail": "Password must be at least 8 characters"}
        assert client.post("/api/auth/login", json={"username": "mgr-fin", "password": PASSWORD}).status_code == 200

    def test_unknown_user_is_a_404(self, client, people, h):
        assert client.post("/api/users/9999/reset-password", json={"password": "long-enough-pw"}, headers=h).status_code == 404

    def test_a_missing_password_is_a_422(self, client, people, h):
        assert client.post(f"/api/users/{people['manager']['id']}/reset-password", json={}, headers=h).status_code == 422

    def test_it_can_revive_a_forgotten_account_but_does_not_reactivate_it(self, client, people, h):
        client.post(f"/api/users/{people['inactive']['id']}/reset-password", json={"password": "long-enough-pw"}, headers=h)
        assert client.post("/api/auth/login", json={"username": "gone", "password": "long-enough-pw"}).status_code == 401

    @pytest.mark.parametrize("who", ["manager", "hod"])
    def test_admin_only(self, client, people, who):
        r = client.post(f"/api/users/{people['admin']['id']}/reset-password", json={"password": "long-enough-pw"}, headers=people[who]["headers"])
        assert r.status_code == 403
        assert client.post("/api/auth/login", json={"username": "hr-admin", "password": PASSWORD}).status_code == 200

    def test_needs_a_session(self, client, people):
        assert client.post("/api/users/1/reset-password", json={"password": "long-enough-pw"}).status_code == 401


class TestDelete:
    def test_removes_the_account_and_its_grants(self, client, people, h, storage):
        r = client.delete(f"/api/users/{people['manager']['id']}", headers=h)
        assert r.status_code == 200 and r.json() == {"deleted": people["manager"]["id"]}
        assert "mgr-fin" not in [u["username"] for u in client.get("/api/users", headers=h).json()]
        with storage.connection() as conn:
            n = conn.execute("SELECT COUNT(*) AS n FROM user_department_access WHERE user_id=%s", (people["manager"]["id"],)).fetchone()["n"]
        assert n == 0

    def test_removes_company_grants_too(self, client, people, h, storage):
        client.delete(f"/api/users/{people['hod']['id']}", headers=h)
        with storage.connection() as conn:
            assert conn.execute("SELECT COUNT(*) AS n FROM user_company_access").fetchone()["n"] == 0

    def test_their_token_stops_working(self, client, people, h):
        client.delete(f"/api/users/{people['manager']['id']}", headers=h)
        assert client.get("/api/me", headers=people["manager"]["headers"]).status_code == 401

    def test_you_cannot_delete_yourself(self, client, people, h):
        r = client.delete(f"/api/users/{people['admin']['id']}", headers=h)
        assert r.status_code == 400 and r.json() == {"detail": "You can't delete your own account"}

    def test_another_admin_can_be_deleted(self, client, people, h):
        assert client.delete(f"/api/users/{people['admin2']['id']}", headers=h).status_code == 200

    def test_unknown_user_is_a_404(self, client, people, h):
        r = client.delete("/api/users/9999", headers=h)
        assert r.status_code == 404 and r.json() == {"detail": "User not found"}

    def test_deleting_twice_is_a_404_the_second_time(self, client, people, h):
        uid = people["manager"]["id"]
        assert client.delete(f"/api/users/{uid}", headers=h).status_code == 200
        assert client.delete(f"/api/users/{uid}", headers=h).status_code == 404

    @pytest.mark.parametrize("who", ["manager", "hod"])
    def test_admin_only(self, client, people, who):
        assert client.delete(f"/api/users/{people['empty_manager']['id']}", headers=people[who]["headers"]).status_code == 403

    def test_needs_a_session(self, client, people):
        assert client.delete("/api/users/1").status_code == 401
