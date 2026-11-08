"""
The application as a whole: the health check, which routes are public, route order, CORS, the catch-all error
handler, and the deployment files that point at all of this.
"""
import json
import logging
import re
import types
from pathlib import Path

import pytest
from fastapi.routing import APIRoute

import main
from app.api.dependencies import get_current_user, require_admin
from app.config import Settings
from app.container import Container
from app.core.clock import FixedClock
from app.factory import create_app
from app.repositories.attendance import AttendanceRepository
from app.services.auth import PasswordHasher
from tests.conftest import JWT_SECRET, _TEST_DB

ROOT = Path(__file__).resolve().parent.parent


def routes():
    return [r for r in main.app.routes if isinstance(r, APIRoute)]


def dependency_calls(dependant):
    out = []
    for d in dependant.dependencies:
        out.append(d.call)
        out.extend(dependency_calls(d))
    return out


def load_app_copy(monkeypatch, cors):
    """A second application built with CORS_ORIGINS set as given (read from the environment, as in production)."""
    env = {"DATABASE_URL": _TEST_DB, "JWT_SECRET": JWT_SECRET, "AUDIT_ANCHOR_INTERVAL_MINUTES": "0"}
    if cors is not None:
        env["CORS_ORIGINS"] = cors
    settings = Settings.from_env(env)
    container = Container(settings, clock=FixedClock("2026-10-26"), hasher=PasswordHasher(rounds=4))
    return types.SimpleNamespace(app=create_app(container), _origins=list(settings.cors_origins))


class TestHealth:
    def test_answers_without_any_credentials(self, client):
        r = client.get("/api/health")
        assert r.status_code == 200 and r.json() == {"status": "ok"}

    def test_does_not_touch_the_database(self, client, container, monkeypatch):
        monkeypatch.setattr(container.database, "_get_pool", lambda: (_ for _ in ()).throw(RuntimeError("no database")))
        assert client.get("/api/health").status_code == 200

    def test_only_get_is_allowed(self, client):
        assert client.post("/api/health").status_code == 405


class TestWhichRoutesArePublic:
    PUBLIC = {"/api/health", "/api/auth/login", "/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc"}
    ADMIN_ONLY = {
        ("POST", "/api/upload"), ("GET", "/api/uploads"), ("DELETE", "/api/uploads/{batch_id}"),
        ("GET", "/api/departments/all"), ("GET", "/api/users"), ("POST", "/api/users"),
        ("PATCH", "/api/users/{user_id}"), ("POST", "/api/users/{user_id}/reset-password"),
        ("DELETE", "/api/users/{user_id}"), ("GET", "/api/audit"), ("GET", "/api/audit/verify"),
    }

    def test_every_api_route_requires_a_session_except_login_and_health(self):
        guards = {get_current_user, require_admin}
        unprotected = {r.path for r in routes() if not guards & set(dependency_calls(r.dependant))}
        assert unprotected <= {"/api/health", "/api/auth/login"}, unprotected - {"/api/health", "/api/auth/login"}
        assert unprotected == {"/api/health", "/api/auth/login"}

    def test_the_only_routes_open_without_a_session_are_the_known_ones(self):
        open_paths = {getattr(r, "path", None) for r in main.app.routes}
        api_paths = {r.path for r in routes()}
        assert open_paths - api_paths <= self.PUBLIC

    def test_exactly_these_routes_are_admin_only(self):
        found = set()
        for r in routes():
            if require_admin in dependency_calls(r.dependant):
                found |= {(m, r.path) for m in r.methods}
        assert found == self.ADMIN_ONLY

    def test_the_full_list_of_endpoints(self):
        found = set()
        for r in routes():
            found |= {(m, r.path) for m in r.methods}
        assert found == {
            ("GET", "/api/health"), ("POST", "/api/auth/login"), ("GET", "/api/me"), ("POST", "/api/upload"),
            ("GET", "/api/uploads"), ("DELETE", "/api/uploads/{batch_id}"), ("GET", "/api/periods"),
            ("GET", "/api/overview"), ("GET", "/api/companies"), ("GET", "/api/departments"),
            ("GET", "/api/departments/all"), ("GET", "/api/departments/{dept:path}"),
            ("GET", "/api/departments/{dept:path}/report"), ("GET", "/api/employees/search"),
            ("GET", "/api/employees/{emp_no}"), ("GET", "/api/employees/{emp_no}/report"), ("GET", "/api/analytics"),
            ("GET", "/api/users"), ("POST", "/api/users"), ("PATCH", "/api/users/{user_id}"),
            ("POST", "/api/users/{user_id}/reset-password"), ("DELETE", "/api/users/{user_id}"),
            ("GET", "/api/audit"), ("GET", "/api/audit/verify"),
            ("GET", "/api/me/preferences"), ("PUT", "/api/me/preferences"), ("GET", "/api/data-status"), ("POST", "/api/me/password"),
        }

    def test_literal_paths_are_registered_before_the_path_parameter_that_would_shadow_them(self):
        paths = [r.path for r in routes()]
        assert paths.index("/api/departments/all") < paths.index("/api/departments/{dept:path}")
        assert paths.index("/api/employees/search") < paths.index("/api/employees/{emp_no}")

    def test_the_literal_paths_really_are_reachable(self, client, people):
        assert client.get("/api/departments/all", headers=people["admin"]["headers"]).status_code == 200
        assert client.get("/api/employees/search?q=ab", headers=people["admin"]["headers"]).status_code == 200

    def test_an_unknown_route_is_a_404_whether_or_not_you_are_signed_in(self, client, people):
        assert client.get("/api/nope").status_code == 404
        assert client.get("/api/nope", headers=people["admin"]["headers"]).status_code == 404

    def test_the_wrong_method_is_a_405(self, client, people):
        assert client.post("/api/overview", headers=people["admin"]["headers"]).status_code == 405
        assert client.put("/api/users", headers=people["admin"]["headers"]).status_code == 405


class TestCatchAllErrorHandler:
    def boom(self, monkeypatch):
        def explode(*a, **k):
            raise ZeroDivisionError("secret internal detail at /srv/app/analytics_core.py")
        monkeypatch.setattr(AttendanceRepository, "employee_stats", explode)

    def test_an_unexpected_error_is_a_generic_500(self, client, people, monkeypatch):
        self.boom(monkeypatch)
        r = client.get("/api/overview", headers=people["admin"]["headers"])
        assert r.status_code == 500
        assert r.json() == {"detail": "Something went wrong. Please try again."}

    def test_the_client_never_sees_the_exception_or_a_path(self, client, people, monkeypatch):
        self.boom(monkeypatch)
        r = client.get("/api/overview", headers=people["admin"]["headers"])
        for leak in ("ZeroDivisionError", "secret internal detail", "/srv/app", "Traceback", ".py"):
            assert leak not in r.text

    def test_the_error_is_logged_with_the_request_and_the_stack(self, client, people, monkeypatch, caplog):
        self.boom(monkeypatch)
        with caplog.at_level(logging.ERROR, logger="attendance-api"):
            client.get("/api/overview", headers=people["admin"]["headers"])
        assert "Unhandled error on GET /api/overview" in caplog.text
        assert "ZeroDivisionError" in caplog.text

    def test_expected_errors_keep_their_own_message(self, client, people):
        r = client.get("/api/employees/NOPE", headers=people["admin"]["headers"])
        assert r.status_code == 404 and r.json() == {"detail": "Employee not found"}

    def test_a_validation_error_is_a_422_that_names_the_field(self, client, people):
        r = client.get("/api/overview?days=abc", headers=people["admin"]["headers"])
        assert r.status_code == 422
        assert "days" in json.dumps(r.json())

    def test_the_app_keeps_working_after_an_error(self, client, people, monkeypatch):
        self.boom(monkeypatch)
        client.get("/api/overview", headers=people["admin"]["headers"])
        monkeypatch.undo()
        assert client.get("/api/health").status_code == 200

    def test_a_database_failure_is_a_generic_500_too(self, client, people, container, monkeypatch):
        monkeypatch.setattr(container.database, "_pool", None)
        monkeypatch.setattr(container.database, "_dsn", None)
        r = client.get("/api/me", headers=people["admin"]["headers"])
        assert r.status_code == 500 and "DATABASE_URL" not in r.text


class TestCors:
    def preflight(self, mod, origin, headers="authorization"):
        from fastapi.testclient import TestClient
        c = TestClient(mod.app, raise_server_exceptions=False)
        return c.options("/api/overview", headers={"Origin": origin, "Access-Control-Request-Method": "GET",
                                                   "Access-Control-Request-Headers": headers})

    def test_with_nothing_configured_no_other_origin_is_allowed_and_a_warning_is_logged(self, storage, monkeypatch, caplog):
        with caplog.at_level(logging.WARNING, logger="attendance-api"):
            mod = load_app_copy(monkeypatch, None)
        assert mod._origins == []
        assert "CORS_ORIGINS is not set" in caplog.text
        r = self.preflight(mod, "https://anything.example")
        assert r.status_code == 400 and "access-control-allow-origin" not in r.headers

    def test_an_explicit_star_still_allows_everything_but_says_so(self, storage, monkeypatch, caplog):
        with caplog.at_level(logging.WARNING, logger="attendance-api"):
            mod = load_app_copy(monkeypatch, "  *  ")
        assert mod._origins == ["*"] and "CORS_ORIGINS is '*'" in caplog.text
        assert self.preflight(mod, "https://anything.example").headers["access-control-allow-origin"] == "*"

    def test_a_list_of_origins_is_split_and_trimmed(self, storage, monkeypatch):
        mod = load_app_copy(monkeypatch, " https://a.vercel.app , https://b.vercel.app ,, ")
        assert mod._origins == ["https://a.vercel.app", "https://b.vercel.app"]

    def test_a_listed_origin_is_allowed_and_echoed_back(self, storage, monkeypatch, caplog):
        with caplog.at_level(logging.WARNING, logger="attendance-api"):
            mod = load_app_copy(monkeypatch, "https://a.vercel.app,https://b.vercel.app")
        assert "CORS_ORIGINS is not set" not in caplog.text
        for origin in ("https://a.vercel.app", "https://b.vercel.app"):
            r = self.preflight(mod, origin)
            assert r.status_code == 200 and r.headers["access-control-allow-origin"] == origin

    def test_an_unlisted_origin_is_refused(self, storage, monkeypatch):
        mod = load_app_copy(monkeypatch, "https://a.vercel.app")
        r = self.preflight(mod, "https://evil.example")
        assert r.status_code == 400 and "access-control-allow-origin" not in r.headers

    def test_an_origin_that_only_starts_like_a_listed_one_is_refused(self, storage, monkeypatch):
        mod = load_app_copy(monkeypatch, "https://a.vercel.app")
        assert self.preflight(mod, "https://a.vercel.app.evil.example").status_code == 400
        assert self.preflight(mod, "http://a.vercel.app").status_code == 400

    def test_the_authorization_header_and_every_method_are_allowed(self, storage, monkeypatch):
        mod = load_app_copy(monkeypatch, "https://a.vercel.app")
        r = self.preflight(mod, "https://a.vercel.app", "authorization,content-type")
        assert r.status_code == 200
        allowed = r.headers["access-control-allow-headers"].lower()
        assert "authorization" in allowed and "content-type" in allowed
        for method in ("GET", "POST", "PATCH", "DELETE"):
            assert method in r.headers["access-control-allow-methods"]

    def test_a_real_response_carries_the_header_for_a_listed_origin(self, storage, monkeypatch):
        from fastapi.testclient import TestClient
        mod = load_app_copy(monkeypatch, "https://a.vercel.app")
        c = TestClient(mod.app)
        r = c.get("/api/health", headers={"Origin": "https://a.vercel.app"})
        assert r.headers["access-control-allow-origin"] == "https://a.vercel.app"
        assert "access-control-allow-origin" not in c.get("/api/health", headers={"Origin": "https://evil.example"}).headers

    def test_cookies_are_not_involved_so_credentials_are_not_allowed(self, storage, monkeypatch):
        mod = load_app_copy(monkeypatch, "https://a.vercel.app")
        r = self.preflight(mod, "https://a.vercel.app")
        assert "access-control-allow-credentials" not in r.headers

    def test_cors_answers_before_the_rate_limit_and_the_session_check(self, client):
        r = client.options("/api/overview", headers={"Origin": "http://x.example", "Access-Control-Request-Method": "GET"})
        assert r.status_code == 200


class TestDeploymentFiles:
    def read(self, name):
        return (ROOT / name).read_text()

    def test_the_start_command_is_the_same_everywhere_and_points_at_a_real_app(self):
        assert "uvicorn main:app" in self.read("Procfile")
        assert "uvicorn main:app" in self.read("render.yaml")
        assert "uvicorn main:app" in json.loads(self.read("railway.json"))["deploy"]["startCommand"]
        assert hasattr(main, "app")

    def test_the_health_check_paths_point_at_the_health_route(self):
        assert re.search(r"healthCheckPath:\s*/api/health", self.read("render.yaml"))
        assert json.loads(self.read("railway.json"))["deploy"]["healthcheckPath"] == "/api/health"
        assert "/api/health" in {r.path for r in routes()}

    def test_the_port_comes_from_the_platform(self):
        assert "--port $PORT" in self.read("Procfile")
        assert "--host 0.0.0.0" in self.read("Procfile")

    def test_render_provisions_a_database_and_hands_it_to_the_app(self):
        text = self.read("render.yaml")
        assert "key: DATABASE_URL" in text and "fromDatabase" in text

    def test_the_python_version_is_pinned_exactly(self):
        assert re.fullmatch(r"python-3\.\d+\.\d+\s*", self.read("runtime.txt"))

    def test_every_dependency_is_pinned_to_an_exact_version(self):
        lines = [l.strip() for l in self.read("requirements.txt").splitlines() if l.strip() and not l.startswith("#")]
        assert lines
        for l in lines:
            assert re.fullmatch(r"[A-Za-z0-9_.\[\]-]+==\d+(\.\d+)*", l), l

    def test_the_libraries_the_code_imports_are_all_listed(self):
        listed = {re.split(r"[=\[]", l)[0].lower().replace("_", "-")
                  for l in self.read("requirements.txt").splitlines() if l.strip()}
        for needed in ("fastapi", "uvicorn", "openpyxl", "python-multipart", "reportlab", "psycopg2-binary", "bcrypt", "pyjwt"):
            assert needed in listed, needed

    def test_secrets_and_local_databases_are_not_committed(self):
        ignored = self.read(".gitignore")
        assert ".env" in ignored and "venv/" in ignored
