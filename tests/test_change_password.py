"""POST /api/me/password: any signed in account changes its own password."""
import pytest

from tests.conftest import PASSWORD

NEW = "a-brand-new-passphrase"


def change(client, who, current=PASSWORD, new=NEW):
    return client.post("/api/me/password", json={"current_password": current, "new_password": new}, headers=who["headers"])


def login(client, who, password):
    return client.post("/api/auth/login", json={"username": who["username"], "password": password})


@pytest.mark.parametrize("who", ["admin", "hod", "manager", "empty_manager"])
def test_every_role_can_change_their_own_password(client, people, who):
    r = change(client, people[who])
    assert r.status_code == 200 and r.json()["token_type"] == "bearer"
    assert login(client, people[who], NEW).status_code == 200
    assert login(client, people[who], PASSWORD).status_code == 401


def test_the_returned_token_works_and_the_old_one_does_not(client, people):
    who = people["manager"]
    token = change(client, who).json()["access_token"]
    assert client.get("/api/me", headers={"Authorization": f"Bearer {token}"}).status_code == 200
    assert client.get("/api/me", headers=who["headers"]).status_code == 401  # every other session is signed out


def test_a_wrong_current_password_is_refused_and_changes_nothing(client, people):
    r = change(client, people["manager"], current="not-my-password")
    assert r.status_code == 400 and "current password" in r.json()["detail"].lower()
    assert login(client, people["manager"], PASSWORD).status_code == 200


def test_the_current_password_is_rate_limited(client, people):
    codes = [change(client, people["manager"], current=f"wrong-guess-{i}").status_code for i in range(12)]
    assert 429 in codes
    assert change(client, people["manager"]).status_code == 429  # even the right one waits


@pytest.mark.parametrize("new,why", [("short", "at least"), (PASSWORD, "different"), ("x" * 100, "at most")])
def test_a_weak_or_unchanged_password_is_refused(client, people, new, why):
    r = change(client, people["manager"], new=new)
    assert r.status_code == 400 and why in r.json()["detail"]


def test_needs_a_session_and_both_fields(client, people):
    assert client.post("/api/me/password", json={"current_password": PASSWORD, "new_password": NEW}).status_code == 401
    assert client.post("/api/me/password", json={"new_password": NEW}, headers=people["manager"]["headers"]).status_code == 422


def test_it_is_recorded_in_the_audit_log_without_the_password(client, people):
    change(client, people["manager"])
    rows = client.get("/api/audit", headers=people["admin"]["headers"]).json()
    rows = rows["entries"] if isinstance(rows, dict) else rows
    entry = [e for e in rows if e["action"] == "user.change_password"][0]
    assert "mgr-fin" in str(entry)  # the entry names who did it
    assert NEW not in str(rows) and PASSWORD not in str(rows)


def test_an_inactive_account_cannot_change_a_password(client, people):
    assert change(client, people["inactive"]).status_code == 401
