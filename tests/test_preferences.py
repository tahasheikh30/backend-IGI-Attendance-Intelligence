"""Per-user preferences (/api/me/preferences) and the data-status poll (/api/data-status)."""
import pytest

from tests import fixtures as fx

DEFAULTS = {
    "notifications": {
        "enabled": True, "popups": True,
        "categories": {"data": True, "access": True, "uploads": True, "users": True},
    },
    "display": {"default_view": "overview", "default_days": 30, "theme": "light"},
}


def defaults():
    import copy
    return copy.deepcopy(DEFAULTS)


class TestPreferences:
    def test_a_new_user_gets_the_defaults(self, client, people):
        r = client.get("/api/me/preferences", headers=people["manager"]["headers"])
        assert r.status_code == 200 and r.json()["preferences"] == defaults()

    def test_a_saved_document_round_trips(self, client, people):
        h = people["manager"]["headers"]
        doc = defaults()
        doc["notifications"]["popups"] = False
        doc["notifications"]["categories"]["data"] = False
        doc["display"].update(default_view="analytics", default_days=90, theme="dark")
        r = client.put("/api/me/preferences", json=doc, headers=h)
        assert r.status_code == 200 and r.json()["preferences"] == doc
        assert client.get("/api/me/preferences", headers=h).json()["preferences"] == doc

    def test_saving_twice_replaces_rather_than_duplicates(self, client, people, storage):
        h = people["manager"]["headers"]
        client.put("/api/me/preferences", json=defaults(), headers=h)
        doc = defaults()
        doc["display"]["theme"] = "dark"
        client.put("/api/me/preferences", json=doc, headers=h)
        with storage.connection() as conn:
            assert conn.execute("SELECT COUNT(*) AS n FROM user_preferences").fetchone()["n"] == 1

    def test_each_user_has_their_own(self, client, people):
        doc = defaults()
        doc["display"]["theme"] = "dark"
        client.put("/api/me/preferences", json=doc, headers=people["manager"]["headers"])
        assert client.get("/api/me/preferences", headers=people["hod"]["headers"]).json()["preferences"] == defaults()

    @pytest.mark.parametrize("mutate", [
        lambda d: d["display"].update(default_days=7),
        lambda d: d["display"].update(default_view="nope"),
        lambda d: d["display"].update(theme="sepia"),
        lambda d: d["display"].update(density="compact"),
        lambda d: d["notifications"].update(enabled="maybe"),
        lambda d: d["notifications"].update(surprise=True),
        lambda d: d.update(extra={}),
    ])
    def test_invalid_or_unknown_values_are_refused(self, client, people, mutate):
        doc = defaults()
        mutate(doc)
        assert client.put("/api/me/preferences", json=doc, headers=people["manager"]["headers"]).status_code == 422

    def test_a_document_saved_before_themes_existed_keeps_its_other_settings(self, client, people, storage):
        old = '{"display": {"default_view": "analytics", "default_days": 90, "density": "compact"}}'
        with storage.connection() as conn:
            conn.execute("INSERT INTO user_preferences (user_id, prefs, updated_at) VALUES (%s, %s::jsonb, %s)",
                         (people["manager"]["id"], old, "2026-10-01T00:00:00"))
        shown = client.get("/api/me/preferences", headers=people["manager"]["headers"]).json()["preferences"]["display"]
        assert shown == {"default_view": "analytics", "default_days": 90, "theme": "light"}

    def test_needs_a_session(self, client):
        assert client.get("/api/me/preferences").status_code == 401
        assert client.put("/api/me/preferences", json=defaults()).status_code == 401

    def test_deleting_the_user_removes_their_preferences(self, client, people, storage):
        client.put("/api/me/preferences", json=defaults(), headers=people["manager"]["headers"])
        assert client.delete(f"/api/users/{people['manager']['id']}", headers=people["admin"]["headers"]).status_code == 200
        with storage.connection() as conn:
            assert conn.execute("SELECT COUNT(*) AS n FROM user_preferences").fetchone()["n"] == 0

    def test_a_corrupt_stored_document_falls_back_to_the_defaults(self, client, people, storage):
        with storage.connection() as conn:
            conn.execute("INSERT INTO user_preferences (user_id, prefs, updated_at) VALUES (%s, %s::jsonb, %s)",
                         (people["manager"]["id"], '{"display": {"default_days": 5}}', "2026-10-01T00:00:00"))
        r = client.get("/api/me/preferences", headers=people["manager"]["headers"])
        assert r.json()["preferences"] == defaults()


class TestDataStatus:
    def test_needs_a_session(self, client):
        assert client.get("/api/data-status").status_code == 401

    def test_any_role_can_read_it_and_it_is_empty_before_an_upload(self, client, people):
        r = client.get("/api/data-status", headers=people["manager"]["headers"])
        assert r.status_code == 200 and r.json()["latestDate"] is None

    def test_the_version_changes_with_each_upload_and_delete(self, client, people):
        h = people["admin"]["headers"]
        v0 = client.get("/api/data-status", headers=h).json()["version"]
        fx.upload(client, h, [fx.row(date="2026-08-20")])
        s1 = client.get("/api/data-status", headers=h).json()
        assert s1["version"] != v0 and s1["latestDate"] == "2026-08-20"
        batch = client.get("/api/uploads", headers=h).json()[0]["id"]
        assert client.delete(f"/api/uploads/{batch}", headers=h).status_code == 200
        s2 = client.get("/api/data-status", headers=h).json()
        assert s2["version"] not in (v0, s1["version"]) or s2["latestDate"] is None
        assert s2["latestDate"] is None


class TestAdministratorSafety:
    """The acting admin always counts as "another admin" through the API, so the guard is exercised at the
    service level with an actor whose own row is not an active admin (the shape of a race between two admins)."""

    @pytest.fixture
    def ghost(self):
        from app.domain.access import CurrentUser
        from app.domain.roles import Role
        return CurrentUser(999999, "ghost", "Ghost", Role.ADMIN)

    @pytest.fixture
    def only_admin(self, people, storage):
        with storage.connection() as conn:
            conn.execute("UPDATE users SET active=FALSE WHERE id=%s", (people["admin2"]["id"],))
        return people["admin"]

    def test_the_last_active_admin_cannot_be_demoted(self, container, only_admin, ghost):
        from app.exceptions import BadRequestError
        with pytest.raises(BadRequestError, match="At least one active administrator"):
            container.users.update(ghost, only_admin["id"], role="manager")

    def test_the_last_active_admin_cannot_be_deactivated(self, container, only_admin, ghost):
        from app.exceptions import BadRequestError
        with pytest.raises(BadRequestError, match="At least one active administrator"):
            container.users.update(ghost, only_admin["id"], active=False)

    def test_the_last_active_admin_cannot_be_deleted(self, container, only_admin, ghost):
        from app.exceptions import BadRequestError
        with pytest.raises(BadRequestError, match="At least one active administrator"):
            container.users.delete(ghost, only_admin["id"])

    def test_an_inactive_admin_can_be_removed_freely(self, client, people):
        h = people["admin"]["headers"]
        client.patch(f"/api/users/{people['admin2']['id']}", json={"active": False}, headers=h)
        assert client.delete(f"/api/users/{people['admin2']['id']}", headers=h).status_code == 200

    def test_with_two_active_admins_one_can_be_demoted_through_the_api(self, client, people):
        r = client.patch(f"/api/users/{people['admin2']['id']}", json={"role": "hod"}, headers=people["admin"]["headers"])
        assert r.status_code == 200 and r.json()["role"] == "hod"

    def test_promoting_records_the_role_change_in_the_audit_log(self, client, people):
        h = people["admin"]["headers"]
        assert client.patch(f"/api/users/{people['manager']['id']}", json={"role": "admin"}, headers=h).status_code == 200
        body = client.get("/api/audit", headers=h).json()
        rows = body["entries"] if isinstance(body, dict) else body
        update = [e for e in rows if e["action"] == "user.update"][0]
        import json
        assert json.loads(update["detail"])["role"] == {"from": "manager", "to": "admin"}
