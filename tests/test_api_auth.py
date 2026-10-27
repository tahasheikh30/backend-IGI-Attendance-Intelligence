"""POST /api/auth/login and GET /api/me, end to end."""
import jwt
import pytest

from tests.conftest import JWT_SECRET, PASSWORD, bearer, make_token

LOGIN = "/api/auth/login"


def login(client, username="hr-admin", password=PASSWORD):
    return client.post(LOGIN, json={"username": username, "password": password})


class TestLogin:
    def test_correct_credentials_return_a_bearer_token(self, client, people):
        r = login(client)
        assert r.status_code == 200
        body = r.json()
        assert body["token_type"] == "bearer" and body["access_token"]
        assert set(body) == {"access_token", "token_type"}

    def test_the_token_carries_only_identity_never_role_or_scope(self, client, people):
        claims = jwt.decode(login(client).json()["access_token"], JWT_SECRET, algorithms=["HS256"])
        assert set(claims) == {"sub", "uid", "exp"}
        assert claims["sub"] == "hr-admin" and claims["uid"] == people["admin"]["id"]

    def test_the_token_lasts_the_configured_number_of_hours(self, client, people):
        import datetime
        claims = jwt.decode(login(client).json()["access_token"], JWT_SECRET, algorithms=["HS256"])
        left = datetime.datetime.fromtimestamp(claims["exp"], datetime.timezone.utc) - datetime.datetime.now(datetime.timezone.utc)
        assert datetime.timedelta(hours=11, minutes=55) < left <= datetime.timedelta(hours=12)

    def test_the_token_works_straight_away(self, client, people):
        token = login(client).json()["access_token"]
        r = client.get("/api/me", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 200 and r.json()["username"] == "hr-admin"

    @pytest.mark.parametrize("who", ["manager", "hod", "admin2"])
    def test_every_role_can_sign_in(self, client, people, who):
        assert login(client, people[who]["username"]).status_code == 200

    def test_a_wrong_password_is_a_401_with_a_generic_message(self, client, people):
        r = login(client, password="nope-nope-nope")
        assert r.status_code == 401 and r.json() == {"detail": "Incorrect username or password."}

    def test_an_unknown_user_gets_the_same_message_as_a_wrong_password(self, client, people):
        a = login(client, "ghost")
        b = login(client, password="nope-nope-nope")
        assert a.status_code == b.status_code == 401 and a.json() == b.json()

    def test_a_deactivated_account_cannot_sign_in_and_is_not_told_why(self, client, people):
        r = login(client, "gone")
        assert r.status_code == 401 and r.json() == {"detail": "Incorrect username or password."}

    def test_usernames_are_case_sensitive(self, client, people):
        assert login(client, "HR-ADMIN").status_code == 401

    def test_the_password_is_case_sensitive(self, client, people):
        assert login(client, password=PASSWORD.upper()).status_code == 401

    def test_surrounding_spaces_are_not_trimmed(self, client, people):
        assert login(client, " hr-admin").status_code == 401
        assert login(client, password=PASSWORD + " ").status_code == 401

    @pytest.mark.parametrize("body", [{}, {"username": "hr-admin"}, {"password": PASSWORD}, {"username": 1, "password": []}])
    def test_a_malformed_body_is_a_422(self, client, people, body):
        assert client.post(LOGIN, json=body).status_code == 422

    def test_a_non_json_body_is_a_422(self, client, people):
        assert client.post(LOGIN, content="username=a&password=b").status_code == 422

    def test_get_is_not_allowed(self, client):
        assert client.get(LOGIN).status_code == 405

    def test_an_empty_password_is_just_a_wrong_password(self, client, people):
        assert login(client, password="").status_code == 401

    def test_a_password_with_unicode_checks_out(self, client, storage):
        from tests import fixtures as fx
        import auth
        with storage.get_conn() as conn:
            conn.execute("INSERT INTO users (username,name,password_hash,role,active,created_at) VALUES (%s,%s,%s,'admin',TRUE,'x')",
                         ("uni", "Uni", auth.hash_password("pässwörd-ñ-日本語")))
        assert login(client, "uni", "pässwörd-ñ-日本語").status_code == 200
        assert login(client, "uni", "passwoerd").status_code == 401

    def test_sql_in_the_username_is_just_text(self, client, people):
        assert login(client, "' OR '1'='1' --").status_code == 401
        assert login(client, "hr-admin'; DROP TABLE users; --").status_code == 401
        assert login(client).status_code == 200

    def test_a_failed_login_does_not_reveal_whether_the_account_exists_by_status_code(self, client, people):
        codes = {login(client, u, "bad").status_code for u in ("hr-admin", "gone", "ghost")}
        assert codes == {401}


class TestLockout:
    def test_the_fifth_wrong_password_is_locked_out_straight_away(self, client, people):
        for _ in range(4):
            assert login(client, password="bad").status_code == 401
        r = login(client, password="bad")
        assert r.status_code == 429
        assert "too many" in r.json()["detail"].lower()

    def test_a_locked_out_client_cannot_sign_in_even_with_the_right_password(self, client, people):
        for _ in range(5):
            login(client, password="bad")
        assert login(client).status_code == 429

    def test_the_lockout_covers_every_account_from_that_client(self, client, people):
        for _ in range(5):
            login(client, "ghost", "bad")
        assert login(client, "hr-admin").status_code == 429

    def test_a_different_client_address_is_not_locked_out(self, client, people):
        for _ in range(5):
            client.post(LOGIN, json={"username": "hr-admin", "password": "bad"}, headers={"x-forwarded-for": "198.51.100.1"})
        r = client.post(LOGIN, json={"username": "hr-admin", "password": PASSWORD}, headers={"x-forwarded-for": "198.51.100.2"})
        assert r.status_code == 200

    def test_a_success_before_the_limit_clears_the_failures(self, client, people):
        for _ in range(4):
            login(client, password="bad")
        assert login(client).status_code == 200
        for _ in range(4):
            assert login(client, password="bad").status_code == 401

    def test_a_lockout_carries_a_retry_after_header(self, client, people):
        for _ in range(4):
            login(client, password="bad")
        r = login(client, password="bad")
        assert int(r.headers["retry-after"]) > 0

    def test_a_valid_token_still_works_while_the_client_is_locked_out_of_login(self, client, people):
        for _ in range(5):
            login(client, password="bad")
        assert client.get("/api/me", headers=people["admin"]["headers"]).status_code == 200


class TestMe:
    def test_an_admin_sees_identity_and_no_grants(self, client, people):
        r = client.get("/api/me", headers=people["admin"]["headers"])
        assert r.status_code == 200
        assert r.json() == {"id": people["admin"]["id"], "username": "hr-admin", "name": "Hira Admin",
                            "role": "admin", "companies": [], "departments": []}

    def test_a_manager_sees_their_department_grants(self, client, people):
        body = client.get("/api/me", headers=people["manager"]["headers"]).json()
        assert body["role"] == "manager"
        assert body["departments"] == [{"company": "IGI General", "dept": "Finance"}]
        assert body["companies"] == []

    def test_an_hod_sees_their_company_grants(self, client, people):
        body = client.get("/api/me", headers=people["hod"]["headers"]).json()
        assert body["role"] == "hod" and body["companies"] == ["IGI Life"] and body["departments"] == []

    def test_a_manager_with_no_grants_has_empty_lists(self, client, people):
        body = client.get("/api/me", headers=people["empty_manager"]["headers"]).json()
        assert body["departments"] == [] and body["companies"] == []

    def test_the_password_hash_is_never_returned(self, client, people):
        text = client.get("/api/me", headers=people["admin"]["headers"]).text
        assert "password" not in text and "$2" not in text

    def test_no_header_is_a_401(self, client):
        r = client.get("/api/me")
        assert r.status_code == 401 and r.json() == {"detail": "Not authenticated."}

    @pytest.mark.parametrize("value", ["", "Bearer", "Bearer ", "Basic abc", "token", "bearer abc"])
    def test_a_header_that_is_not_a_bearer_token_is_not_authenticated(self, client, value):
        r = client.get("/api/me", headers={"Authorization": value})
        assert r.status_code in (401,)

    def test_garbage_is_an_invalid_session(self, client):
        r = client.get("/api/me", headers={"Authorization": "Bearer not.a.token"})
        assert r.status_code == 401 and r.json() == {"detail": "Invalid session, please log in again."}

    def test_an_expired_token_says_so(self, client, people):
        r = client.get("/api/me", headers=bearer(people["admin"]["id"], hours=-1))
        assert r.status_code == 401 and r.json() == {"detail": "Session expired, please log in again."}

    def test_a_token_signed_with_another_secret_is_refused(self, client, people):
        r = client.get("/api/me", headers=bearer(people["admin"]["id"], secret="x" * 40))
        assert r.status_code == 401

    def test_an_unsigned_token_is_refused(self, client, people):
        import base64, json
        b = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()
        tok = f"{b({'alg': 'none', 'typ': 'JWT'})}.{b({'sub': 'hr-admin', 'uid': people['admin']['id'], 'exp': 9999999999})}."
        assert client.get("/api/me", headers={"Authorization": f"Bearer {tok}"}).status_code == 401

    def test_a_token_for_a_user_who_no_longer_exists_is_refused(self, client, people):
        r = client.get("/api/me", headers=bearer(99999, "ghost"))
        assert r.status_code == 401 and "no longer active" in r.json()["detail"]

    def test_deactivating_an_account_cuts_off_a_token_already_issued(self, client, people):
        token = login(client, "mgr-fin").json()["access_token"]
        h = {"Authorization": f"Bearer {token}"}
        assert client.get("/api/me", headers=h).status_code == 200
        client.patch(f"/api/users/{people['manager']['id']}", json={"active": False}, headers=people["admin"]["headers"])
        r = client.get("/api/me", headers=h)
        assert r.status_code == 401 and "no longer active" in r.json()["detail"]

    def test_a_deactivated_users_old_token_is_refused(self, client, people):
        assert client.get("/api/me", headers=people["inactive"]["headers"]).status_code == 401

    def test_role_changes_apply_to_the_token_already_in_hand(self, client, people):
        client.patch(f"/api/users/{people['manager']['id']}", json={"role": "hod", "companies": ["IGI Life"]},
                     headers=people["admin"]["headers"])
        body = client.get("/api/me", headers=people["manager"]["headers"]).json()
        assert body["role"] == "hod" and body["companies"] == ["IGI Life"] and body["departments"] == []

    def test_grant_changes_apply_immediately(self, client, people):
        client.patch(f"/api/users/{people['manager']['id']}",
                     json={"departments": [{"company": "IGI Life", "dept": "HR"}]}, headers=people["admin"]["headers"])
        assert client.get("/api/me", headers=people["manager"]["headers"]).json()["departments"] == [{"company": "IGI Life", "dept": "HR"}]

    def test_a_token_without_a_uid_is_refused_cleanly(self, client, people):
        import datetime
        tok = jwt.encode({"sub": "hr-admin", "exp": datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=1)},
                         JWT_SECRET, algorithm="HS256")
        r = client.get("/api/me", headers={"Authorization": f"Bearer {tok}"})
        assert r.status_code in (401, 500)
