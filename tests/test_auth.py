"""
Sign in: passwords, the brute force lockout, session tokens, and loading the signed-in user. (Who may open
which department is in test_access.py.)
"""
import datetime
import logging
import types

import bcrypt
import jwt
import pytest

from app.api.dependencies import require_admin
from app.core.http import client_ip
from app.exceptions import AppError
from app.services.auth import AuthService, LoginThrottle, PasswordHasher, TokenService
from tests import fixtures as fx
from tests.conftest import JWT_SECRET, PASSWORD, bearer, make_token


class Req:
    """The two things client_ip reads from a request: the headers and the client address."""

    def __init__(self, ip="10.0.0.1", forwarded=None):
        self.headers = {"x-forwarded-for": forwarded} if forwarded else {}
        self.client = types.SimpleNamespace(host=ip) if ip else None


@pytest.fixture
def clock():
    """Control the time the lockout sees. `clock[0]` is the current time in seconds; advance it by hand."""
    return [1_800_000_000.0]


@pytest.fixture
def service(container, clock):
    throttle = LoginThrottle(max_failures=5, lockout_seconds=15 * 60, now=lambda: clock[0])
    return AuthService(container.uow_factory, container.hasher, container.tokens, throttle)


@pytest.fixture
def attempt(service):
    def run(username, password, **req):
        return service.login(client_ip(Req(**req)), username, password)
    return run


class TestPasswordHasher:
    @pytest.mark.real_bcrypt
    def test_produces_a_bcrypt_hash_at_the_production_work_factor(self):
        h = PasswordHasher().hash("a-strong-password")
        assert h.startswith("$2b$12$")
        assert bcrypt.checkpw(b"a-strong-password", h.encode())

    def test_the_work_factor_can_be_chosen(self):
        assert PasswordHasher(rounds=5).hash("a-strong-password").startswith("$2b$05$")

    def test_the_hash_is_not_the_password_and_does_not_contain_it(self):
        h = PasswordHasher(4).hash("a-strong-password")
        assert "a-strong-password" not in h and h != "a-strong-password"

    def test_the_same_password_hashes_differently_every_time(self):
        hasher = PasswordHasher(4)
        assert hasher.hash("same-password-1") != hasher.hash("same-password-1")

    def test_verify_accepts_the_right_password_and_refuses_a_wrong_one(self):
        hasher = PasswordHasher(4)
        h = hasher.hash("a-strong-password")
        assert hasher.verify("a-strong-password", h)
        assert not hasher.verify("a-strong-passwore", h)

    def test_non_ascii_passwords_work(self):
        hasher = PasswordHasher(4)
        assert hasher.verify("pässwörd-密码-пароль", hasher.hash("pässwörd-密码-пароль"))

    def test_a_password_longer_than_bcrypt_can_hold_never_verifies(self):
        hasher = PasswordHasher(4)
        h = hasher.hash("x" * 72)
        assert hasher.verify("x" * 72, h)
        assert not hasher.verify("x" * 73, h)         # bcrypt would ignore the extra byte; we refuse instead

    def test_the_limit_is_in_bytes_not_characters(self):
        assert PasswordHasher.MAX_PASSWORD_BYTES == 72
        assert not PasswordHasher(4).verify("é" * 40, PasswordHasher(4).hash("é" * 30))      # 80 bytes


class TestClientIdentity:
    def test_the_connection_address_is_used_by_default(self):
        assert client_ip(Req("1.2.3.4")) == "1.2.3.4"

    def test_the_address_the_trusted_proxy_appended_is_the_client_and_is_trimmed(self):
        assert client_ip(Req("10.0.0.1", " 6.6.6.6 , 203.0.113.9 ")) == "203.0.113.9"

    def test_an_address_the_client_put_at_the_front_is_not_believed(self):
        assert client_ip(Req("10.0.0.1", "1.1.1.1, 203.0.113.9")) == "203.0.113.9"

    def test_two_trusted_proxies_means_the_second_from_the_right(self):
        assert client_ip(Req("10.0.0.1", "9.9.9.9, 203.0.113.9, 172.16.0.5"), trusted_proxies=2) == "203.0.113.9"

    def test_a_header_shorter_than_the_proxy_chain_falls_back_to_the_peer(self):
        assert client_ip(Req("10.0.0.1", "203.0.113.9"), trusted_proxies=2) == "10.0.0.1"

    def test_with_no_trusted_proxy_the_header_is_ignored(self):
        assert client_ip(Req("10.0.0.1", "203.0.113.9"), trusted_proxies=0) == "10.0.0.1"

    def test_an_empty_header_falls_back_to_the_peer(self):
        assert client_ip(Req("10.0.0.1", " , ")) == "10.0.0.1"

    def test_a_single_forwarded_address(self):
        assert client_ip(Req("10.0.0.1", "203.0.113.9")) == "203.0.113.9"

    def test_no_client_at_all_is_unknown(self):
        assert client_ip(Req(ip=None)) == "unknown"


class TestLogin:
    @pytest.fixture(autouse=True)
    def _bind(self, attempt):
        self.attempt = attempt

    def test_a_valid_login_returns_a_signed_token_for_that_account(self, people):
        claims = jwt.decode(self.attempt("hr-admin", PASSWORD), JWT_SECRET, algorithms=["HS256"])
        assert claims["sub"] == "hr-admin" and claims["uid"] == people["admin"]["id"]

    def test_the_token_carries_identity_only_never_role_or_scope(self, people):
        claims = jwt.decode(self.attempt("mgr-fin", PASSWORD), JWT_SECRET, algorithms=["HS256"])
        assert set(claims) == {"sub", "uid", "pwd", "jti", "exp"}      # pwd is a fingerprint, not the hash

    def test_the_token_expires_after_the_configured_number_of_hours(self, people, container):
        tokens = TokenService(JWT_SECRET, expire_hours=2.0)
        claims = jwt.decode(tokens.issue(1, "u", "hash"), JWT_SECRET, algorithms=["HS256"])
        left = claims["exp"] - datetime.datetime.now(datetime.timezone.utc).timestamp()
        assert 2 * 3600 - 10 < left <= 2 * 3600

    def test_the_default_session_is_twelve_hours(self, people):
        claims = jwt.decode(self.attempt("hr-admin", PASSWORD), JWT_SECRET, algorithms=["HS256"])
        left = claims["exp"] - datetime.datetime.now(datetime.timezone.utc).timestamp()
        assert 11.9 * 3600 < left <= 12 * 3600

    def test_the_token_is_hs256(self, people):
        assert jwt.get_unverified_header(self.attempt("hr-admin", PASSWORD))["alg"] == "HS256"

    def test_every_role_can_sign_in(self, people):
        for name in ("hr-admin", "hod-life", "mgr-fin", "mgr-none", "hod-none"):
            assert self.attempt(name, PASSWORD)

    def test_a_wrong_password_is_a_401_with_a_plain_message(self, people):
        with pytest.raises(AppError) as e:
            self.attempt("hr-admin", "wrong-password")
        assert (e.value.status_code, e.value.detail) == (401, "Incorrect username or password.")

    def test_an_unknown_username_gets_exactly_the_same_answer_as_a_wrong_password(self, people):
        with pytest.raises(AppError) as unknown:
            self.attempt("nobody-here", PASSWORD)
        with pytest.raises(AppError) as wrong:
            self.attempt("hr-admin", "wrong-password")
        assert (unknown.value.status_code, unknown.value.detail) == (wrong.value.status_code, wrong.value.detail)

    def test_a_deactivated_account_cannot_sign_in_and_is_not_told_why(self, people):
        with pytest.raises(AppError) as e:
            self.attempt("gone", PASSWORD)
        assert (e.value.status_code, e.value.detail) == (401, "Incorrect username or password.")

    def test_the_username_is_case_sensitive(self, people):
        with pytest.raises(AppError):
            self.attempt("HR-ADMIN", PASSWORD)

    def test_an_empty_username_or_password_is_refused(self, people):
        for u, p in (("", PASSWORD), ("hr-admin", ""), ("", "")):
            with pytest.raises(AppError) as e:
                self.attempt(u, p)
            assert e.value.status_code == 401

    def test_a_password_with_surrounding_spaces_is_not_trimmed(self, people):
        with pytest.raises(AppError):
            self.attempt("hr-admin", f" {PASSWORD} ")

    def test_sql_in_the_username_is_just_a_wrong_username(self, people):
        with pytest.raises(AppError) as e:
            self.attempt("' OR '1'='1' --", "x")
        assert e.value.status_code == 401

    def test_a_missing_signing_secret_is_a_configuration_error_not_a_login(self, people, container, clock):
        service = AuthService(container.uow_factory, container.hasher, TokenService(None, 12), LoginThrottle())
        with pytest.raises(RuntimeError, match="JWT_SECRET is not set"):
            service.login("c", "hr-admin", PASSWORD)

    def test_a_failed_login_is_logged_without_the_password(self, people, caplog):
        with caplog.at_level(logging.INFO, logger="auth"):
            with pytest.raises(AppError):
                self.attempt("hr-admin", "super-secret-guess")
            self.attempt("hr-admin", PASSWORD)
        text = caplog.text
        assert "Failed login attempt for username='hr-admin'" in text
        assert "Successful login for username='hr-admin' (role=admin)" in text
        assert "super-secret-guess" not in text and PASSWORD not in text


class TestLockout:
    @pytest.fixture(autouse=True)
    def _bind(self, attempt):
        self.attempt = attempt

    def fail(self, n, **req):
        for _ in range(n):
            with pytest.raises(AppError) as e:
                self.attempt("hr-admin", "bad", **req)
        return e.value

    def test_four_failures_are_four_plain_401s(self, people):
        for _ in range(4):
            with pytest.raises(AppError) as e:
                self.attempt("hr-admin", "bad")
            assert e.value.status_code == 401

    def test_the_fifth_failure_is_the_one_that_gets_the_lockout_response(self, people, clock):
        last = self.fail(5)
        assert last.status_code == 429
        assert last.detail == "Too many failed login attempts. Try again in 15 minutes."
        assert last.headers["Retry-After"] == "900"

    def test_once_locked_out_even_the_right_password_is_refused(self, people, clock):
        self.fail(5)
        with pytest.raises(AppError) as e:
            self.attempt("hr-admin", PASSWORD)
        assert e.value.status_code == 429

    def test_the_lockout_covers_every_username_from_that_client(self, people, clock):
        self.fail(5)
        with pytest.raises(AppError) as e:
            self.attempt("mgr-fin", PASSWORD)
        assert e.value.status_code == 429

    def test_other_clients_are_not_affected(self, people, clock):
        self.fail(5, ip="10.0.0.1")
        assert self.attempt("hr-admin", PASSWORD, ip="10.0.0.2")

    def test_guessing_different_usernames_counts_against_the_same_client(self, people, clock):
        for name in ("a", "b", "c", "d"):
            with pytest.raises(AppError):
                self.attempt(name, "x")
        with pytest.raises(AppError) as e:
            self.attempt("e", "x")
        assert e.value.status_code == 429

    def test_a_forwarded_address_is_what_is_locked_not_the_proxy(self, people, clock):
        self.fail(5, ip="10.0.0.1", forwarded="203.0.113.9")
        assert self.attempt("hr-admin", PASSWORD, ip="10.0.0.1", forwarded="198.51.100.4")
        with pytest.raises(AppError) as e:
            self.attempt("hr-admin", PASSWORD, ip="10.0.0.1", forwarded="203.0.113.9")
        assert e.value.status_code == 429

    def test_a_successful_login_clears_the_failures(self, people, clock):
        self.fail(4)
        assert self.attempt("hr-admin", PASSWORD)
        self.fail(4)                                   # four more would be eight in total without the reset
        assert self.attempt("hr-admin", PASSWORD)

    def test_the_lockout_ends_after_fifteen_minutes(self, people, clock):
        self.fail(5)
        clock[0] += 15 * 60 - 1
        with pytest.raises(AppError) as e:
            self.attempt("hr-admin", PASSWORD)
        assert e.value.status_code == 429
        clock[0] += 2
        assert self.attempt("hr-admin", PASSWORD)

    def test_failures_older_than_the_window_stop_counting(self, people, clock):
        self.fail(4)
        clock[0] += 15 * 60 + 1
        self.fail(4)                    # these four are the only ones that count now
        assert self.attempt("hr-admin", PASSWORD)

    def test_the_wait_is_reported_in_whole_minutes_rounded_up(self, people, clock):
        self.fail(5)
        clock[0] += 14 * 60 + 30         # 30 seconds left
        with pytest.raises(AppError) as e:
            self.attempt("hr-admin", PASSWORD)
        assert e.value.detail == "Too many failed login attempts. Try again in 1 minute."
        assert e.value.headers["Retry-After"] == "30"

    def test_the_wait_is_never_reported_as_zero_minutes(self, people, clock):
        self.fail(5)
        clock[0] += 15 * 60 - 1
        with pytest.raises(AppError) as e:
            self.attempt("hr-admin", PASSWORD)
        assert e.value.headers["Retry-After"] == "1"
        assert "1 minute." in e.value.detail

    def test_plural_minutes(self, people, clock):
        self.fail(5)
        clock[0] += 60
        with pytest.raises(AppError) as e:
            self.attempt("hr-admin", PASSWORD)
        assert "14 minutes." in e.value.detail

    def test_a_lockout_is_logged(self, people, clock, caplog):
        with caplog.at_level(logging.WARNING, logger="auth"):
            self.fail(5)
        assert "Login lockout in effect for client 10.0.0.1" in caplog.text


class TestLoginThrottle:
    """The throttle on its own, with no database."""

    def make(self, clock, **kw):
        return LoginThrottle(now=lambda: clock[0], **kw)

    def test_the_defaults_are_five_attempts_and_fifteen_minutes(self):
        t = LoginThrottle()
        assert (t._max_failures, t._lockout_seconds) == (5, 900)

    def test_checking_does_nothing_below_the_limit(self, clock):
        t = self.make(clock)
        for _ in range(4):
            t.record_failure("c")
        t.check("c")
        t.record_failure("c")
        with pytest.raises(AppError):
            t.check("c")

    def test_a_client_never_seen_is_fine(self, clock):
        t = self.make(clock)
        t.check("never-seen")
        t.record_success("never-seen")

    def test_the_limits_are_configurable(self, clock):
        t = self.make(clock, max_failures=2, lockout_seconds=60)
        t.record_failure("c")
        t.record_failure("c")
        with pytest.raises(AppError) as e:
            t.check("c")
        assert e.value.headers["Retry-After"] == "60"
        clock[0] += 61
        t.check("c")

    def test_a_clean_client_leaves_no_trace_in_memory(self, clock):
        t = self.make(clock)
        t.record_failure("c")
        clock[0] += 16 * 60
        t.check("c")
        assert "c" not in t._failures

    def test_reset_forgets_everyone(self, clock):
        t = self.make(clock, max_failures=1)
        t.record_failure("c")
        t.reset()
        t.check("c")


class TestTokens:
    tokens = TokenService(JWT_SECRET, 12)

    def decode(self, header):
        return self.tokens.read(header)

    def test_a_good_token_decodes(self, people):
        claims = self.decode(f"Bearer {make_token(5, 'x')}")
        assert claims["uid"] == 5 and claims["sub"] == "x"

    def test_a_token_it_issued_reads_back(self):
        claims = self.decode(f"Bearer {self.tokens.issue(7, 'someone', 'hash')}")
        assert (claims["uid"], claims["sub"]) == (7, "someone")

    @pytest.mark.parametrize("header", [None, "", "Basic abc", "bearer abc", "Bearerabc", "Token abc", "abc"])
    def test_a_missing_or_wrongly_shaped_header_is_not_authenticated(self, header):
        with pytest.raises(AppError) as e:
            self.decode(header)
        assert (e.value.status_code, e.value.detail) == (401, "Not authenticated.")

    def test_an_empty_token_is_an_invalid_session(self):
        with pytest.raises(AppError) as e:
            self.decode("Bearer ")
        assert (e.value.status_code, e.value.detail) == (401, "Invalid session, please log in again.")

    def test_an_expired_token_says_the_session_expired(self):
        with pytest.raises(AppError) as e:
            self.decode(f"Bearer {make_token(1, hours=-1)}")
        assert (e.value.status_code, e.value.detail) == (401, "Session expired, please log in again.")

    def test_a_token_signed_with_another_secret_is_invalid(self):
        with pytest.raises(AppError) as e:
            self.decode(f"Bearer {make_token(1, secret='another-secret-another-secret-another-1234')}")
        assert e.value.detail == "Invalid session, please log in again."

    def test_a_tampered_token_is_invalid(self):
        head, body, sig = make_token(1).split(".")
        with pytest.raises(AppError) as e:
            self.decode(f"Bearer {head}.{body[:-2]}xx.{sig}")
        assert e.value.status_code == 401

    def test_an_unsigned_token_is_invalid(self):
        unsigned = jwt.encode({"sub": "x", "uid": 1}, key=None, algorithm="none")
        with pytest.raises(AppError) as e:
            self.decode(f"Bearer {unsigned}")
        assert e.value.status_code == 401

    @pytest.mark.parametrize("alg", ["HS384", "HS512"])
    def test_only_hs256_is_accepted(self, alg):
        with pytest.raises(AppError) as e:
            self.decode(f"Bearer {make_token(1, alg=alg)}")
        assert e.value.status_code == 401

    def test_garbage_is_invalid(self):
        with pytest.raises(AppError) as e:
            self.decode("Bearer not.a.token")
        assert e.value.status_code == 401

    def test_extra_spaces_around_the_token_are_tolerated(self):
        assert self.decode(f"Bearer   {make_token(1)}  ")["uid"] == 1

    def test_a_missing_secret_is_a_configuration_error(self):
        with pytest.raises(RuntimeError, match="JWT_SECRET is not set"):
            TokenService(None, 12).read(f"Bearer {make_token(1)}")
        with pytest.raises(RuntimeError, match="JWT_SECRET is not set"):
            TokenService("", 12).issue(1, "u", "hash")


class TestAuthenticate:
    """AuthService.authenticate: from an Authorization header to a CurrentUser with fresh grants."""

    @pytest.fixture(autouse=True)
    def _bind(self, service):
        self.service = service

    def user(self, p, **kw):
        return self.service.authenticate(bearer(p["id"], p["username"], **kw)["Authorization"])

    def test_an_admin_has_no_scope_lists(self, people):
        u = self.user(people["admin"])
        assert u.to_dict() == {"id": people["admin"]["id"], "username": "hr-admin", "name": "Hira Admin",
                               "role": "admin", "companies": [], "departments": []}

    def test_a_manager_carries_their_department_grants(self, people):
        u = self.user(people["manager"]).to_dict()
        assert u["role"] == "manager" and u["departments"] == [{"company": "IGI General", "dept": "Finance"}]
        assert u["companies"] == []

    def test_an_hod_carries_their_company_grants(self, people):
        u = self.user(people["hod"]).to_dict()
        assert u["role"] == "hod" and u["companies"] == ["IGI Life"] and u["departments"] == []

    def test_an_account_with_no_grants_is_authenticated_with_empty_scope(self, people):
        assert self.user(people["empty_manager"]).to_dict()["departments"] == []
        assert self.user(people["empty_hod"]).to_dict()["companies"] == []

    def test_grants_are_sorted(self, storage):
        m = fx.add_user(storage, "m", "manager", departments=[("B", "z"), ("A", "y"), ("A", "x")])
        u = self.service.authenticate(bearer(m["id"], "m")["Authorization"])
        assert [(d.company, d.dept) for d in u.departments] == [("A", "x"), ("A", "y"), ("B", "z")]

    def test_a_managers_company_grants_are_not_used_and_an_hods_department_grants_neither(self, storage):
        m = fx.add_user(storage, "m", "manager", companies=["X"], departments=[("A", "x")])
        h = fx.add_user(storage, "h", "hod", companies=["X"], departments=[("A", "x")])
        um = self.service.authenticate(bearer(m["id"])["Authorization"])
        uh = self.service.authenticate(bearer(h["id"])["Authorization"])
        assert um.companies == () and uh.departments == ()

    def test_a_deactivated_account_is_refused_even_with_a_valid_token(self, people):
        with pytest.raises(AppError) as e:
            self.user(people["inactive"])
        assert (e.value.status_code, e.value.detail) == (401, "This account is no longer active. Contact an admin.")

    def test_deactivating_takes_effect_on_the_very_next_request(self, people, storage):
        assert self.user(people["manager"])
        with storage.connection() as conn:
            conn.execute("UPDATE users SET active = FALSE WHERE id = %s", (people["manager"]["id"],))
        with pytest.raises(AppError) as e:
            self.user(people["manager"])
        assert e.value.status_code == 401

    def test_a_deleted_account_is_refused(self, people, storage):
        with storage.connection() as conn:
            conn.execute("DELETE FROM users WHERE id = %s", (people["manager"]["id"],))
        with pytest.raises(AppError) as e:
            self.user(people["manager"])
        assert e.value.status_code == 401

    def test_a_change_of_role_takes_effect_without_a_new_token(self, people, storage):
        assert self.user(people["manager"]).role == "manager"
        with storage.connection() as conn:
            conn.execute("UPDATE users SET role = 'admin' WHERE id = %s", (people["manager"]["id"],))
        assert self.user(people["manager"]).role == "admin"

    def test_a_change_of_grants_takes_effect_without_a_new_token(self, people, storage):
        with storage.connection() as conn:
            conn.execute("DELETE FROM user_department_access WHERE user_id = %s", (people["manager"]["id"],))
        assert self.user(people["manager"]).departments == ()

    def test_a_role_claimed_inside_the_token_is_ignored(self, people):
        assert self.user(people["manager"], role="admin").role == "manager"

    def test_a_token_for_one_account_cannot_be_used_as_another_by_changing_the_name(self, people):
        u = self.user({"id": people["manager"]["id"], "username": "hr-admin"})
        assert u.username == "mgr-fin" and u.role == "manager"

    def test_no_header_is_not_authenticated(self, people):
        with pytest.raises(AppError) as e:
            self.service.authenticate(None)
        assert e.value.status_code == 401

    def test_a_token_without_a_user_id_is_refused(self, people):
        header = f"Bearer {jwt.encode({'sub': 'x'}, JWT_SECRET, algorithm='HS256')}"
        with pytest.raises(AppError) as e:
            self.service.authenticate(header)
        assert e.value.status_code == 401


class TestRequireAdmin:
    @pytest.fixture(autouse=True)
    def _bind(self, service):
        self.service = service

    def load(self, p):
        return self.service.authenticate(p["headers"]["Authorization"])

    def test_lets_an_admin_through(self, people):
        u = self.load(people["admin"])
        assert require_admin(u) is u

    @pytest.mark.parametrize("who", ["hod", "manager", "empty_manager", "empty_hod"])
    def test_refuses_everyone_else(self, people, who):
        with pytest.raises(AppError) as e:
            require_admin(self.load(people[who]))
        assert (e.value.status_code, e.value.detail) == (403, "This action requires HR admin access.")
