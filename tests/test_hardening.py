"""Defences against an attacker rather than a mistake: guessing, forging, replaying and flooding."""
import io
import zipfile

import jwt
import pytest
from fastapi.testclient import TestClient

from app.factory import create_app
from app.services import uploads as uploads_module
from app.services.auth import PasswordHasher, TokenService
from tests.conftest import JWT_SECRET, PASSWORD, make_container, make_token

LOGIN = "/api/auth/login"


def post_login(client, username, password, ip="198.51.100.1"):
    # the last X-Forwarded-For entry is the one the trusted proxy appended
    return client.post(LOGIN, json={"username": username, "password": password}, headers={"x-forwarded-for": f"9.9.9.9, {ip}"})


class TestLoginTiming:
    def test_an_unknown_user_still_costs_a_password_check(self, client, people, container, monkeypatch):
        burned = []
        monkeypatch.setattr(container.hasher, "burn", lambda password: burned.append(password))
        assert post_login(client, "nobody-here", "whatever").status_code == 401
        assert burned == ["whatever"]

    def test_an_inactive_user_costs_one_too(self, client, people, container, monkeypatch, storage):
        from tests import fixtures as fx
        fx.add_user(storage, "dormant", "manager", active=False)
        burned = []
        monkeypatch.setattr(container.hasher, "burn", lambda password: burned.append(password))
        assert post_login(client, "dormant", PASSWORD).status_code == 401 and burned == [PASSWORD]

    def test_a_real_user_does_not_burn_an_extra_check(self, client, people, container, monkeypatch):
        burned = []
        monkeypatch.setattr(container.hasher, "burn", lambda password: burned.append(password))
        assert post_login(client, "hr-admin", PASSWORD).status_code == 200 and burned == []

    def test_burning_never_matches_anything_and_does_not_raise(self):
        h = PasswordHasher(4)
        h.burn("x")
        h.burn("y" * 200)

    def test_every_failure_has_the_same_answer(self, client, people, storage):
        from tests import fixtures as fx
        fx.add_user(storage, "dormant", "manager", active=False)
        bodies = {post_login(client, u, p, ip=f"198.51.100.{i}").json()["detail"]
                  for i, (u, p) in enumerate([("nobody", "x"), ("hr-admin", "wrong"), ("dormant", PASSWORD)], start=10)}
        assert bodies == {"Incorrect username or password."}


class TestPerAccountLockout:
    def test_guessing_one_account_from_many_addresses_is_stopped(self, client, people):
        for i in range(10):
            assert post_login(client, "hr-admin", "wrong", ip=f"203.0.113.{i}").status_code in (401, 429)
        r = post_login(client, "hr-admin", PASSWORD, ip="203.0.113.200")        # a fresh address, the right password
        assert r.status_code == 429 and "Retry-After" in r.headers

    def test_the_account_limit_is_looser_than_the_address_limit(self, client, people):
        """A few wrong guesses from different places must not lock a real user out."""
        for i in range(4):
            post_login(client, "hr-admin", "wrong", ip=f"203.0.113.{i}")
        assert post_login(client, "hr-admin", PASSWORD, ip="203.0.113.99").status_code == 200

    def test_the_account_name_is_matched_ignoring_case_and_spaces(self, client, people):
        for i in range(10):
            post_login(client, f"  HR-Admin{' ' * (i % 2)}", "wrong", ip=f"203.0.113.{i}")
        assert post_login(client, "hr-admin", PASSWORD, ip="203.0.113.150").status_code == 429

    def test_other_accounts_are_unaffected(self, client, people):
        for i in range(10):
            post_login(client, "hr-admin", "wrong", ip=f"203.0.113.{i}")
        assert post_login(client, "mgr-fin", PASSWORD, ip="203.0.113.151").status_code == 200

    def test_a_successful_login_clears_the_account_count(self, client, people):
        for i in range(4):
            post_login(client, "hr-admin", "wrong", ip=f"203.0.113.{i}")
        assert post_login(client, "hr-admin", PASSWORD, ip="203.0.113.50").status_code == 200
        for i in range(4):
            post_login(client, "hr-admin", "wrong", ip=f"203.0.113.{60 + i}")
        assert post_login(client, "hr-admin", PASSWORD, ip="203.0.113.99").status_code == 200


class TestTokens:
    def test_a_token_stops_working_when_the_password_is_reset(self, client, people):
        admin = people["admin"]["headers"]
        token = post_login(client, "mgr-fin", PASSWORD).json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
        assert client.get("/api/me", headers=headers).status_code == 200
        r = client.post(f"/api/users/{people['manager']['id']}/reset-password", json={"password": "brand-new-pass"}, headers=admin)
        assert r.status_code == 200
        r = client.get("/api/me", headers=headers)
        assert r.status_code == 401 and "password changed" in r.json()["detail"]
        fresh = post_login(client, "mgr-fin", "brand-new-pass", ip="198.51.100.77").json()["access_token"]
        assert client.get("/api/me", headers={"Authorization": f"Bearer {fresh}"}).status_code == 200

    def test_a_token_without_the_password_fingerprint_is_refused(self, client, people):
        h = {"Authorization": f"Bearer {make_token(people['admin']['id'], 'hr-admin', pwd=None)}"}
        assert client.get("/api/me", headers=h).status_code == 401

    def test_a_token_with_the_wrong_fingerprint_is_refused(self, client, people):
        h = {"Authorization": f"Bearer {make_token(people['admin']['id'], 'hr-admin', pwd='0' * 16)}"}
        assert client.get("/api/me", headers=h).status_code == 401

    @pytest.mark.parametrize("missing", ["exp", "sub", "uid", "pwd"])
    def test_every_required_claim_must_be_present(self, missing):
        claims = {"sub": "x", "uid": 1, "pwd": "p", "exp": 4_102_444_800}
        del claims[missing]
        token = jwt.encode(claims, JWT_SECRET, algorithm="HS256")
        with pytest.raises(Exception) as e:
            TokenService(JWT_SECRET, 1).read(f"Bearer {token}")
        assert getattr(e.value, "status_code", None) == 401

    def test_a_token_signed_with_another_key_is_refused(self, client, people):
        forged = make_token(people["admin"]["id"], "hr-admin", secret="x" * 64)
        assert client.get("/api/me", headers={"Authorization": f"Bearer {forged}"}).status_code == 401

    def test_a_short_signing_secret_is_refused(self):
        with pytest.raises(RuntimeError, match="too short"):
            TokenService("short-secret", 1).issue(1, "u", "hash")

    def test_the_fingerprint_changes_with_the_password_and_hides_the_hash(self):
        a, b = TokenService.fingerprint("$2b$12$aaaa"), TokenService.fingerprint("$2b$12$bbbb")
        assert a != b and len(a) == 16 and "aaaa" not in a


class TestUploadAbuse:
    def make_xlsx_bytes(self):
        from openpyxl import Workbook
        buf = io.BytesIO()
        Workbook().save(buf)
        return buf.getvalue()

    def post(self, client, headers, data, name="x.xlsx"):
        return client.post("/api/upload", files={"file": (name, data, "application/octet-stream")}, headers=headers)

    def test_a_file_over_the_limit_is_refused_even_when_the_size_is_not_declared(self, client, people, container, monkeypatch):
        monkeypatch.setattr(container.uploads, "_max_bytes", 1000)
        r = self.post(client, people["admin"]["headers"], b"x" * 5000)
        assert r.status_code == 400 and "too large" in r.json()["detail"]

    def test_a_zip_that_unpacks_to_far_too_much_is_refused(self, client, people, monkeypatch):
        monkeypatch.setattr(uploads_module, "MAX_UNPACKED_BYTES", 10_000)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("xl/big.xml", b"0" * 1_000_000)             # about 1KB on the wire
        assert len(buf.getvalue()) < 5_000
        r = self.post(client, people["admin"]["headers"], buf.getvalue())
        assert r.status_code == 400 and "too large once unpacked" in r.json()["detail"]

    def test_a_zip_with_an_absurd_number_of_files_is_refused(self, client, people, monkeypatch):
        monkeypatch.setattr(uploads_module, "MAX_ARCHIVE_ENTRIES", 5)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for i in range(20):
                z.writestr(f"f{i}.xml", b"x")
        assert self.post(client, people["admin"]["headers"], buf.getvalue()).status_code == 400

    def test_something_that_is_not_a_zip_is_a_plain_400(self, client, people):
        r = self.post(client, people["admin"]["headers"], b"not a spreadsheet")
        assert r.status_code == 400 and "valid .xlsx" in r.json()["detail"]

    def test_a_normal_workbook_still_gets_past_the_archive_check(self, container):
        import os
        import tempfile
        with tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx") as t:
            t.write(self.make_xlsx_bytes())
        try:
            container.uploads.validate_archive(t.name)
        finally:
            os.unlink(t.name)

    def test_the_xml_parser_used_for_spreadsheets_is_the_hardened_one(self):
        import defusedxml  # noqa: F401
        from openpyxl.xml import DEFUSEDXML
        assert DEFUSEDXML


class TestDocsAreOffByDefault:
    @pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
    def test_the_api_map_is_not_published(self, client, path):
        assert client.get(path).status_code == 404

    def test_it_can_be_switched_on_for_development(self, storage):
        app = create_app(make_container(enable_docs=True))
        c = TestClient(app, raise_server_exceptions=False)
        assert c.get("/openapi.json").status_code == 200 and c.get("/docs").status_code == 200

    @pytest.mark.parametrize("raw, expected", [("true", True), ("1", True), (" YES ", True), ("", False), ("no", False), ("0", False)])
    def test_the_setting_is_read_from_the_environment(self, raw, expected):
        from app.config import Settings
        assert Settings.from_env({"ENABLE_DOCS": raw}).enable_docs is expected
        assert Settings.from_env({}).enable_docs is False


class TestResponsesAreNotCached:
    def test_personal_data_is_marked_no_store(self, client, people):
        r = client.get("/api/me", headers=people["admin"]["headers"])
        assert r.headers["cache-control"] == "no-store"

    def test_errors_are_marked_too(self, client):
        assert client.get("/api/me").headers["cache-control"] == "no-store"


class TestEverySignInIsItsOwnSession:
    def test_two_logins_in_the_same_second_get_different_tokens(self):
        tokens = TokenService(JWT_SECRET, 12)
        a, b = tokens.issue(1, "u", "hash"), tokens.issue(1, "u", "hash")
        assert a != b

    def test_so_they_do_not_share_a_rate_limit_budget(self, client, people, container):
        container.session_limiter.limit = 3
        one = post_login(client, "hr-admin", PASSWORD, ip="198.51.100.1").json()["access_token"]
        two = post_login(client, "hr-admin", PASSWORD, ip="198.51.100.2").json()["access_token"]
        for _ in range(5):
            client.get("/api/me", headers={"Authorization": f"Bearer {one}", "x-forwarded-for": "198.51.100.1"})
        assert client.get("/api/me", headers={"Authorization": f"Bearer {one}", "x-forwarded-for": "198.51.100.1"}).status_code == 429
        assert client.get("/api/me", headers={"Authorization": f"Bearer {two}", "x-forwarded-for": "198.51.100.2"}).status_code == 200
