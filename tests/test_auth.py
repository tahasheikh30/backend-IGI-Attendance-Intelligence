"""
Sign in and access control: passwords, the brute force lockout, session tokens, the role and scope lookups, and the
rule that decides who may open which department.
"""
import datetime
import logging
import types

import bcrypt
import jwt
import pytest
from fastapi import HTTPException

import auth
from tests import fixtures as fx
from tests.conftest import JWT_SECRET, PASSWORD, bearer, make_token


class Req:
    """The two things auth reads from a request: the headers and the client address."""

    def __init__(self, ip="10.0.0.1", forwarded=None):
        self.headers = {"x-forwarded-for": forwarded} if forwarded else {}
        self.client = types.SimpleNamespace(host=ip) if ip else None


def attempt(username, password, **req):
    return auth.login(Req(**req), username, password)


def status_of(exc_info):
    return exc_info.value.status_code


@pytest.fixture
def clock(monkeypatch):
    """Control the time the lockout sees. `clock[0]` is the current time in seconds; advance it by hand."""
    now = [1_800_000_000.0]
    monkeypatch.setattr(auth, "time", types.SimpleNamespace(time=lambda: now[0]))
    return now


class TestHashPassword:
    @pytest.mark.real_bcrypt
    def test_produces_a_bcrypt_hash_at_the_production_work_factor(self):
        h = auth.hash_password("a-strong-password")
        assert h.startswith("$2b$12$")
        assert bcrypt.checkpw(b"a-strong-password", h.encode())

    def test_the_hash_is_not_the_password_and_does_not_contain_it(self):
        h = auth.hash_password("a-strong-password")
        assert "a-strong-password" not in h and h != "a-strong-password"

    def test_the_same_password_hashes_differently_every_time(self):
        assert auth.hash_password("same-password-1") != auth.hash_password("same-password-1")

    def test_a_wrong_password_does_not_verify(self):
        h = auth.hash_password("a-strong-password")
        assert not bcrypt.checkpw(b"a-strong-passwore", h.encode())

    def test_non_ascii_passwords_work(self):
        h = auth.hash_password("pässwörd-密码-пароль")
        assert bcrypt.checkpw("pässwörd-密码-пароль".encode(), h.encode())


class TestClientIdentity:
    def test_the_connection_address_is_used_by_default(self):
        assert auth._client_id(Req("1.2.3.4")) == "1.2.3.4"

    def test_the_first_forwarded_address_wins_and_is_trimmed(self):
        assert auth._client_id(Req("10.0.0.1", " 203.0.113.9 , 70.1.1.1, 10.0.0.1")) == "203.0.113.9"

    def test_a_single_forwarded_address(self):
        assert auth._client_id(Req("10.0.0.1", "203.0.113.9")) == "203.0.113.9"

    def test_no_client_at_all_is_unknown(self):
        assert auth._client_id(Req(ip=None)) == "unknown"


class TestLogin:
    def test_a_valid_login_returns_a_signed_token_for_that_account(self, people):
        token = attempt("hr-admin", PASSWORD)
        claims = jwt.decode(token, JWT_SECRET, algorithms=["HS256"])
        assert claims["sub"] == "hr-admin" and claims["uid"] == people["admin"]["id"]

    def test_the_token_carries_identity_only_never_role_or_scope(self, people):
        claims = jwt.decode(attempt("mgr-fin", PASSWORD), JWT_SECRET, algorithms=["HS256"])
        assert set(claims) == {"sub", "uid", "exp"}

    def test_the_token_expires_after_the_configured_number_of_hours(self, people, monkeypatch):
        monkeypatch.setattr(auth, "TOKEN_EXPIRE_HOURS", 2.0)
        claims = jwt.decode(attempt("hr-admin", PASSWORD), JWT_SECRET, algorithms=["HS256"])
        left = claims["exp"] - datetime.datetime.now(datetime.timezone.utc).timestamp()
        assert 2 * 3600 - 10 < left <= 2 * 3600

    def test_the_default_session_is_twelve_hours(self, people):
        claims = jwt.decode(attempt("hr-admin", PASSWORD), JWT_SECRET, algorithms=["HS256"])
        left = claims["exp"] - datetime.datetime.now(datetime.timezone.utc).timestamp()
        assert 11.9 * 3600 < left <= 12 * 3600

    def test_the_token_is_hs256(self, people):
        assert jwt.get_unverified_header(attempt("hr-admin", PASSWORD))["alg"] == "HS256"

    def test_every_role_can_sign_in(self, people):
        for name in ("hr-admin", "hod-life", "mgr-fin", "mgr-none", "hod-none"):
            assert attempt(name, PASSWORD)

    def test_a_wrong_password_is_a_401_with_a_plain_message(self, people):
        with pytest.raises(HTTPException) as e:
            attempt("hr-admin", "wrong-password")
        assert (e.value.status_code, e.value.detail) == (401, "Incorrect username or password.")

    def test_an_unknown_username_gets_exactly_the_same_answer_as_a_wrong_password(self, people):
        with pytest.raises(HTTPException) as unknown:
            attempt("nobody-here", PASSWORD)
        with pytest.raises(HTTPException) as wrong:
            attempt("hr-admin", "wrong-password")
        assert (unknown.value.status_code, unknown.value.detail) == (wrong.value.status_code, wrong.value.detail)

    def test_a_deactivated_account_cannot_sign_in_and_is_not_told_why(self, people):
        with pytest.raises(HTTPException) as e:
            attempt("gone", PASSWORD)
        assert (e.value.status_code, e.value.detail) == (401, "Incorrect username or password.")

    def test_the_username_is_case_sensitive(self, people):
        with pytest.raises(HTTPException):
            attempt("HR-ADMIN", PASSWORD)

    def test_an_empty_username_or_password_is_refused(self, people):
        for u, p in (("", PASSWORD), ("hr-admin", ""), ("", "")):
            with pytest.raises(HTTPException) as e:
                attempt(u, p)
            assert e.value.status_code == 401

    def test_a_password_with_surrounding_spaces_is_not_trimmed(self, people):
        with pytest.raises(HTTPException):
            attempt("hr-admin", f" {PASSWORD} ")

    def test_sql_in_the_username_is_just_a_wrong_username(self, people):
        with pytest.raises(HTTPException) as e:
            attempt("' OR '1'='1' --", "x")
        assert e.value.status_code == 401

    def test_a_missing_signing_secret_is_a_configuration_error_not_a_login(self, people, monkeypatch):
        monkeypatch.delenv("JWT_SECRET")
        with pytest.raises(RuntimeError, match="JWT_SECRET is not set"):
            attempt("hr-admin", PASSWORD)

    def test_a_failed_login_is_logged_without_the_password(self, people, caplog):
        with caplog.at_level(logging.INFO, logger="auth"):
            with pytest.raises(HTTPException):
                attempt("hr-admin", "super-secret-guess")
            attempt("hr-admin", PASSWORD)
        text = caplog.text
        assert "Failed login attempt for username='hr-admin'" in text
        assert "Successful login for username='hr-admin' (role=admin)" in text
        assert "super-secret-guess" not in text and PASSWORD not in text


class TestLockout:
    def fail(self, n, **req):
        for _ in range(n):
            with pytest.raises(HTTPException) as e:
                attempt("hr-admin", "bad", **req)
        return e.value

    def test_four_failures_are_four_plain_401s(self, people):
        for _ in range(4):
            with pytest.raises(HTTPException) as e:
                attempt("hr-admin", "bad")
            assert e.value.status_code == 401

    def test_the_fifth_failure_is_the_one_that_gets_the_lockout_response(self, people, clock):
        last = self.fail(5)
        assert last.status_code == 429
        assert last.detail == "Too many failed login attempts. Try again in 15 minutes."
        assert last.headers["Retry-After"] == "900"

    def test_once_locked_out_even_the_right_password_is_refused(self, people, clock):
        self.fail(5)
        with pytest.raises(HTTPException) as e:
            attempt("hr-admin", PASSWORD)
        assert e.value.status_code == 429

    def test_the_lockout_covers_every_username_from_that_client(self, people, clock):
        self.fail(5)
        with pytest.raises(HTTPException) as e:
            attempt("mgr-fin", PASSWORD)
        assert e.value.status_code == 429

    def test_other_clients_are_not_affected(self, people, clock):
        self.fail(5, ip="10.0.0.1")
        assert attempt("hr-admin", PASSWORD, ip="10.0.0.2")

    def test_guessing_different_usernames_counts_against_the_same_client(self, people, clock):
        for name in ("a", "b", "c", "d"):
            with pytest.raises(HTTPException):
                attempt(name, "x")
        with pytest.raises(HTTPException) as e:
            attempt("e", "x")
        assert e.value.status_code == 429

    def test_a_forwarded_address_is_what_is_locked_not_the_proxy(self, people, clock):
        self.fail(5, ip="10.0.0.1", forwarded="203.0.113.9")
        assert attempt("hr-admin", PASSWORD, ip="10.0.0.1", forwarded="198.51.100.4")
        with pytest.raises(HTTPException) as e:
            attempt("hr-admin", PASSWORD, ip="10.0.0.1", forwarded="203.0.113.9")
        assert e.value.status_code == 429

    def test_a_successful_login_clears_the_failures(self, people, clock):
        self.fail(4)
        assert attempt("hr-admin", PASSWORD)
        self.fail(4)                                   # four more would be eight in total without the reset
        assert attempt("hr-admin", PASSWORD)

    def test_the_lockout_ends_after_fifteen_minutes(self, people, clock):
        self.fail(5)
        clock[0] += 15 * 60 - 1
        with pytest.raises(HTTPException) as e:
            attempt("hr-admin", PASSWORD)
        assert e.value.status_code == 429
        clock[0] += 2
        assert attempt("hr-admin", PASSWORD)

    def test_failures_older_than_the_window_stop_counting(self, people, clock):
        self.fail(4)
        clock[0] += 15 * 60 + 1
        self.fail(4)                    # these four are the only ones that count now
        assert attempt("hr-admin", PASSWORD)

    def test_the_wait_is_reported_in_whole_minutes_rounded_up(self, people, clock):
        self.fail(5)
        clock[0] += 14 * 60 + 30         # 30 seconds left
        with pytest.raises(HTTPException) as e:
            attempt("hr-admin", PASSWORD)
        assert e.value.detail == "Too many failed login attempts. Try again in 1 minute."
        assert e.value.headers["Retry-After"] == "30"

    def test_the_wait_is_never_reported_as_zero_minutes(self, people, clock):
        self.fail(5)
        clock[0] += 15 * 60 - 1
        with pytest.raises(HTTPException) as e:
            attempt("hr-admin", PASSWORD)
        assert e.value.headers["Retry-After"] == "1"
        assert "1 minute." in e.value.detail

    def test_plural_minutes(self, people, clock):
        self.fail(5)
        clock[0] += 60
        with pytest.raises(HTTPException) as e:
            attempt("hr-admin", PASSWORD)
        assert "14 minutes." in e.value.detail

    def test_a_lockout_is_logged(self, people, clock, caplog):
        with caplog.at_level(logging.WARNING, logger="auth"):
            self.fail(5)
        assert "Login lockout in effect for client 10.0.0.1" in caplog.text

    def test_the_limits_are_five_attempts_and_fifteen_minutes(self):
        assert auth.MAX_FAILED_ATTEMPTS == 5 and auth.LOCKOUT_SECONDS == 900

    def test_check_lockout_on_its_own_does_nothing_below_the_limit(self, clock):
        for _ in range(4):
            auth._record_failure("c")
        auth._check_lockout("c")
        auth._record_failure("c")
        with pytest.raises(HTTPException):
            auth._check_lockout("c")

    def test_record_success_forgets_a_client_that_was_never_seen(self):
        auth._record_success("never-seen")


class TestTokens:
    def decode(self, header):
        return auth._decode_token(header)

    def test_a_good_token_decodes(self, people):
        claims = self.decode(f"Bearer {make_token(5, 'x')}")
        assert claims["uid"] == 5 and claims["sub"] == "x"

    @pytest.mark.parametrize("header", [None, "", "Basic abc", "bearer abc", "Bearerabc", "Token abc", "abc"])
    def test_a_missing_or_wrongly_shaped_header_is_not_authenticated(self, header):
        with pytest.raises(HTTPException) as e:
            self.decode(header)
        assert (e.value.status_code, e.value.detail) == (401, "Not authenticated.")

    def test_an_empty_token_is_an_invalid_session(self):
        with pytest.raises(HTTPException) as e:
            self.decode("Bearer ")
        assert (e.value.status_code, e.value.detail) == (401, "Invalid session, please log in again.")

    def test_an_expired_token_says_the_session_expired(self):
        with pytest.raises(HTTPException) as e:
            self.decode(f"Bearer {make_token(1, hours=-1)}")
        assert (e.value.status_code, e.value.detail) == (401, "Session expired, please log in again.")

    def test_a_token_signed_with_another_secret_is_invalid(self):
        with pytest.raises(HTTPException) as e:
            self.decode(f"Bearer {make_token(1, secret='another-secret-another-secret-another-1234')}")
        assert e.value.detail == "Invalid session, please log in again."

    def test_a_tampered_token_is_invalid(self):
        t = make_token(1)
        head, body, sig = t.split(".")
        forged = f"{head}.{body[:-2]}xx.{sig}"
        with pytest.raises(HTTPException) as e:
            self.decode(f"Bearer {forged}")
        assert e.value.status_code == 401

    def test_an_unsigned_token_is_invalid(self):
        unsigned = jwt.encode({"sub": "x", "uid": 1}, key=None, algorithm="none")
        with pytest.raises(HTTPException) as e:
            self.decode(f"Bearer {unsigned}")
        assert e.value.status_code == 401

    @pytest.mark.parametrize("alg", ["HS384", "HS512"])
    def test_only_hs256_is_accepted(self, alg):
        with pytest.raises(HTTPException) as e:
            self.decode(f"Bearer {make_token(1, alg=alg)}")
        assert e.value.status_code == 401

    def test_garbage_is_invalid(self):
        with pytest.raises(HTTPException) as e:
            self.decode("Bearer not.a.token")
        assert e.value.status_code == 401

    def test_extra_spaces_around_the_token_are_tolerated(self):
        assert self.decode(f"Bearer   {make_token(1)}  ")["uid"] == 1

    def test_a_missing_secret_is_a_configuration_error(self, monkeypatch):
        monkeypatch.delenv("JWT_SECRET")
        with pytest.raises(RuntimeError):
            self.decode(f"Bearer {make_token(1)}")


class TestCurrentUser:
    def user(self, p, **kw):
        return auth.get_current_user(bearer(p["id"], p["username"], **kw)["Authorization"])

    def test_an_admin_has_no_scope_lists(self, people):
        u = self.user(people["admin"])
        assert u == {"id": people["admin"]["id"], "username": "hr-admin", "name": "Hira Admin", "role": "admin",
                     "companies": [], "departments": []}

    def test_a_manager_carries_their_department_grants(self, people):
        u = self.user(people["manager"])
        assert u["role"] == "manager" and u["departments"] == [{"company": "IGI General", "dept": "Finance"}]
        assert u["companies"] == []

    def test_an_hod_carries_their_company_grants(self, people):
        u = self.user(people["hod"])
        assert u["role"] == "hod" and u["companies"] == ["IGI Life"] and u["departments"] == []

    def test_an_account_with_no_grants_is_authenticated_with_empty_scope(self, people):
        assert self.user(people["empty_manager"])["departments"] == []
        assert self.user(people["empty_hod"])["companies"] == []

    def test_grants_are_sorted(self, storage):
        m = fx.add_user(storage, "m", "manager", departments=[("B", "z"), ("A", "y"), ("A", "x")])
        u = auth.get_current_user(bearer(m["id"], "m")["Authorization"])
        assert [(d["company"], d["dept"]) for d in u["departments"]] == [("A", "x"), ("A", "y"), ("B", "z")]

    def test_a_managers_company_grants_are_not_used_and_an_hods_department_grants_neither(self, storage):
        m = fx.add_user(storage, "m", "manager", companies=["X"], departments=[("A", "x")])
        h = fx.add_user(storage, "h", "hod", companies=["X"], departments=[("A", "x")])
        um = auth.get_current_user(bearer(m["id"])["Authorization"])
        uh = auth.get_current_user(bearer(h["id"])["Authorization"])
        assert um["companies"] == [] and uh["departments"] == []

    def test_a_deactivated_account_is_refused_even_with_a_valid_token(self, people):
        with pytest.raises(HTTPException) as e:
            self.user(people["inactive"])
        assert (e.value.status_code, e.value.detail) == (401, "This account is no longer active. Contact an admin.")

    def test_deactivating_takes_effect_on_the_very_next_request(self, people, storage):
        assert self.user(people["manager"])
        with storage.get_conn() as conn:
            conn.execute("UPDATE users SET active = FALSE WHERE id = %s", (people["manager"]["id"],))
        with pytest.raises(HTTPException) as e:
            self.user(people["manager"])
        assert e.value.status_code == 401

    def test_a_deleted_account_is_refused(self, people, storage):
        with storage.get_conn() as conn:
            conn.execute("DELETE FROM users WHERE id = %s", (people["manager"]["id"],))
        with pytest.raises(HTTPException) as e:
            self.user(people["manager"])
        assert e.value.status_code == 401

    def test_a_change_of_role_takes_effect_without_a_new_token(self, people, storage):
        assert self.user(people["manager"])["role"] == "manager"
        with storage.get_conn() as conn:
            conn.execute("UPDATE users SET role = 'admin' WHERE id = %s", (people["manager"]["id"],))
        assert self.user(people["manager"])["role"] == "admin"

    def test_a_change_of_grants_takes_effect_without_a_new_token(self, people, storage):
        with storage.get_conn() as conn:
            conn.execute("DELETE FROM user_department_access WHERE user_id = %s", (people["manager"]["id"],))
        assert self.user(people["manager"])["departments"] == []

    def test_a_role_claimed_inside_the_token_is_ignored(self, people):
        u = self.user(people["manager"], role="admin")
        assert u["role"] == "manager"

    def test_a_token_for_one_account_cannot_be_used_as_another_by_changing_the_name(self, people):
        u = self.user({"id": people["manager"]["id"], "username": "hr-admin"})
        assert u["username"] == "mgr-fin" and u["role"] == "manager"

    def test_no_header_is_not_authenticated(self, people):
        with pytest.raises(HTTPException) as e:
            auth.get_current_user(None)
        assert e.value.status_code == 401


class TestDependencies:
    def test_require_auth_returns_just_the_username(self, people):
        u = auth.get_current_user(people["manager"]["headers"]["Authorization"])
        assert auth.require_auth(u) == "mgr-fin"

    def test_require_admin_lets_an_admin_through(self, people):
        u = auth.get_current_user(people["admin"]["headers"]["Authorization"])
        assert auth.require_admin(u) is u

    @pytest.mark.parametrize("who", ["hod", "manager", "empty_manager", "empty_hod"])
    def test_require_admin_refuses_everyone_else(self, people, who):
        u = auth.get_current_user(people[who]["headers"]["Authorization"])
        with pytest.raises(HTTPException) as e:
            auth.require_admin(u)
        assert (e.value.status_code, e.value.detail) == (403, "This action requires HR admin access.")


class TestScopeHelpers:
    manager = {"role": "manager", "departments": [{"company": "A", "dept": "x"}, {"company": "", "dept": "y"}], "companies": []}
    hod = {"role": "hod", "departments": [], "companies": ["A", "B"]}
    admin = {"role": "admin", "departments": [], "companies": []}

    def test_a_manager_is_scoped_by_department_pairs_only(self):
        assert auth.dept_scope_for(self.manager) == [("A", "x"), ("", "y")]
        assert auth.company_scope_for(self.manager) is None

    def test_an_hod_is_scoped_by_company_only(self):
        assert auth.company_scope_for(self.hod) == ["A", "B"]
        assert auth.dept_scope_for(self.hod) is None

    def test_an_admin_is_not_scoped(self):
        assert auth.dept_scope_for(self.admin) is None and auth.company_scope_for(self.admin) is None

    def test_a_manager_without_grants_gets_an_empty_scope_not_none(self):
        assert auth.dept_scope_for({"role": "manager", "departments": [], "companies": []}) == []

    def test_an_hod_without_grants_gets_an_empty_scope_not_none(self):
        assert auth.company_scope_for({"role": "hod", "departments": [], "companies": []}) == []

    def test_the_scope_list_is_a_copy(self):
        scope = auth.company_scope_for(self.hod)
        scope.append("C")
        assert self.hod["companies"] == ["A", "B"]

    def test_exactly_one_scope_applies_to_each_role(self):
        for u in (self.manager, self.hod, self.admin):
            applied = [s for s in (auth.dept_scope_for(u), auth.company_scope_for(u)) if s is not None]
            assert len(applied) == (0 if u["role"] == "admin" else 1)


class TestDepartmentAccess:
    def check(self, user, dept, company):
        try:
            auth.assert_department_access(user, dept, company)
            return None
        except HTTPException as e:
            return e

    def mgr(self, *pairs):
        return {"role": "manager", "companies": [], "departments": [{"company": c, "dept": d} for c, d in pairs]}

    def hod(self, *companies):
        return {"role": "hod", "departments": [], "companies": list(companies)}

    def test_an_admin_may_open_anything(self):
        admin = {"role": "admin", "departments": [], "companies": []}
        assert self.check(admin, "Finance", "IGI General") is None
        assert self.check(admin, "Whatever", None) is None
        assert self.check(admin, "", "") is None

    def test_a_manager_may_open_exactly_the_pairs_granted(self):
        m = self.mgr(("IGI General", "Finance"))
        assert self.check(m, "Finance", "IGI General") is None

    def test_a_manager_may_not_open_the_same_department_name_in_another_company(self):
        e = self.check(self.mgr(("IGI General", "Finance")), "Finance", "IGI Life")
        assert (e.status_code, e.detail) == (403, "You don't have access to this department.")

    def test_a_manager_may_not_open_another_department_in_a_granted_company(self):
        assert self.check(self.mgr(("IGI General", "Finance")), "IT", "IGI General").status_code == 403

    def test_a_manager_who_leaves_the_company_out_matches_only_a_grant_with_no_company(self):
        assert self.check(self.mgr(("", "Ops")), "Ops", None) is None
        assert self.check(self.mgr(("", "Ops")), "Ops", "") is None
        assert self.check(self.mgr(("IGI General", "Ops")), "Ops", None).status_code == 403

    def test_a_manager_with_no_grants_may_open_nothing(self):
        assert self.check(self.mgr(), "Finance", "IGI General").status_code == 403

    def test_a_manager_with_several_grants_may_open_each(self):
        m = self.mgr(("A", "x"), ("B", "y"))
        assert self.check(m, "x", "A") is None and self.check(m, "y", "B") is None
        assert self.check(m, "x", "B").status_code == 403

    def test_department_names_are_compared_exactly(self):
        m = self.mgr(("A", "Finance"))
        assert self.check(m, "finance", "A").status_code == 403
        assert self.check(m, "Finance ", "A").status_code == 403

    def test_an_hod_may_open_any_department_of_a_granted_company(self):
        assert self.check(self.hod("IGI Life"), "Anything", "IGI Life") is None

    def test_an_hod_may_not_open_another_company(self):
        e = self.check(self.hod("IGI Life"), "Finance", "IGI General")
        assert (e.status_code, e.detail) == (403, "You don't have access to that company.")

    def test_an_hod_with_one_company_may_leave_the_company_out(self):
        assert self.check(self.hod("IGI Life"), "Finance", None) is None

    def test_an_hod_is_not_let_in_to_a_record_that_has_a_blank_company(self):
        """"" means a real record with no company (not "unspecified"), which no company grant covers."""
        assert self.check(self.hod("IGI Life"), "Finance", "").status_code == 403

    def test_effective_company_fills_in_the_single_company_only_when_none_was_given(self):
        assert auth.effective_company(self.hod("IGI Life"), None) == "IGI Life"
        assert auth.effective_company(self.hod("IGI Life"), "X") == "X"
        assert auth.effective_company(self.hod("A", "B"), None) is None
        assert auth.effective_company(self.hod(), None) is None
        assert auth.effective_company(self.mgr(("A", "x")), None) is None

    def test_an_hod_with_two_companies_must_say_which(self):
        e = self.check(self.hod("A", "B"), "Finance", None)
        assert (e.status_code, e.detail) == (400, "Please specify a company - you have access to more than one.")

    def test_an_hod_with_two_companies_may_open_either_when_named(self):
        h = self.hod("A", "B")
        assert self.check(h, "x", "A") is None and self.check(h, "x", "B") is None
        assert self.check(h, "x", "C").status_code == 403

    def test_an_hod_with_no_grants_may_open_nothing(self):
        assert self.check(self.hod(), "x", "A").status_code == 403
        assert self.check(self.hod(), "x", None).status_code == 400

    def test_company_names_are_compared_exactly(self):
        assert self.check(self.hod("IGI Life"), "x", "igi life").status_code == 403
