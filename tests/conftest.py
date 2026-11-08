"""
Shared fixtures. Every test gets its own ``Container`` (the app's composition root) built with explicit
settings, a fixed clock and a cheap password hasher, so nothing is shared between tests and nothing needs
monkey-patching.

The tests need a PostgreSQL database to talk to, because that is what the app uses (the analytics queries use
Postgres only features such as to_char, EXTRACT(EPOCH ...) and ::date casts). Point TEST_DATABASE_URL at an
empty database whose name contains "test" (default:
postgresql://postgres:postgres@localhost:5432/attendance_test), for example

    docker run -d -p 5432:5432 -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=attendance_test postgres:16

The suite refuses to run against anything that is not clearly a test database (and never against a hosted
one such as Supabase, Railway or Render), because every test empties the tables.

No test touches the network. Spreadsheets are built in memory in the real export layout (tests/fixtures.py),
"today" is frozen where a test depends on it, and sign in is real: tests mint tokens signed with the test
secret, and a few go through POST /api/auth/login.
"""
import datetime
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

_TEST_DB = os.environ.get("TEST_DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/attendance_test")
_parsed = urlparse(_TEST_DB)
_HOSTED = ("supabase", "railway", "rlwy", "render.com", "amazonaws", "neon.tech", "herokuapp")
if any(h in (_parsed.hostname or "") for h in _HOSTED) or "test" not in _parsed.path.lower():
    raise SystemExit(f"Refusing to run: TEST_DATABASE_URL must point at a throwaway database whose name contains "
                     f"'test' (every test empties the tables). Got host={_parsed.hostname!r} db={_parsed.path!r}.")

JWT_SECRET = "test-secret-test-secret-test-secret-test-secret-1234"

os.environ.pop("CORS_ORIGINS", None)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import bcrypt  # noqa: E402
import jwt  # noqa: E402
import pytest  # noqa: E402

PASSWORD = "correct-horse-battery"
FROZEN_TODAY = "2026-10-26"        # a Monday; the "last 30 days" window then starts on 2026-09-26

_FAST_HASH = bcrypt.hashpw(PASSWORD.encode(), bcrypt.gensalt(rounds=4)).decode()


# ---------------------------------------------------------------------------------------------------------------
# Tokens and headers
# ---------------------------------------------------------------------------------------------------------------
def make_token(uid, username="someone", *, secret=JWT_SECRET, alg="HS256", hours=1, headers=None, **claims) -> str:
    """A session token the way auth.login signs one."""
    exp = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=hours)
    from app.services.auth import TokenService
    # `pwd` ties a token to the password it was issued under; every seeded account has _FAST_HASH.
    payload = {"sub": username, "uid": uid, "pwd": TokenService.fingerprint(_FAST_HASH), "exp": exp, **claims}
    payload = {k: v for k, v in payload.items() if v is not None}
    return jwt.encode(payload, secret, algorithm=alg, headers=headers)


def bearer(uid, username="someone", **kw) -> dict:
    return {"Authorization": f"Bearer {make_token(uid, username, **kw)}"}


# ---------------------------------------------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------------------------------------------
_schema_ready = False

ALL_TABLES = (
    "user_preferences, user_department_access, user_company_access, users, attendance, upload_batches, employees, audit_log"
)


# Frontends the suite pretends to be; anything else is a cross-origin request the app must refuse.
TEST_ORIGINS = ("http://localhost:5173", "http://x.example")


def make_settings(**overrides):
    from app.config import Settings
    overrides.setdefault("cors_origins", TEST_ORIGINS)
    overrides.setdefault("audit_anchor_interval_minutes", 0)  # no background thread; tests call run_once()
    return Settings(database_url=_TEST_DB, jwt_secret=JWT_SECRET, token_expire_hours=12.0, **overrides)


def make_container(*, today=FROZEN_TODAY, rounds=4, **settings):
    """A Container wired for tests: fixed clock, `rounds` bcrypt work factor, the throwaway database."""
    from app.container import Container
    from app.core.clock import FixedClock
    from app.services.auth import PasswordHasher
    return Container(make_settings(**settings), clock=FixedClock(today), hasher=PasswordHasher(rounds=rounds))


@pytest.fixture
def container(request):
    """The app's dependencies, fresh for every test (so the login lockout and rate limit start empty).
    bcrypt at its production work factor takes a quarter of a second per hash, which adds up over hundreds
    of tests: hash with 4 rounds unless a test is marked `real_bcrypt`."""
    rounds = 12 if request.node.get_closest_marker("real_bcrypt") else 4
    c = make_container(rounds=rounds)
    yield c
    c.close()


@pytest.fixture
def storage(container):
    """An empty database (tables emptied, ids restarted). It is the container's own Database."""
    global _schema_ready
    db = container.database
    if not _schema_ready:
        db.init_schema()
        _schema_ready = True
    with db.connection() as conn:
        # the audit log refuses TRUNCATE in the app's schema; the test reset switches that guard off for a moment
        conn.run("ALTER TABLE audit_log DISABLE TRIGGER audit_log_no_truncate")
        conn.run(f"TRUNCATE {ALL_TABLES} RESTART IDENTITY CASCADE")
        conn.run("ALTER TABLE audit_log ENABLE TRIGGER audit_log_no_truncate")
    return db


@pytest.fixture
def today(container):
    return container.clock.today()


@pytest.fixture
def client(storage, container):
    """A test client for the real app on an empty database, with today frozen."""
    from fastapi.testclient import TestClient
    from app.factory import create_app
    with TestClient(create_app(container), raise_server_exceptions=False) as c:
        yield c


@pytest.fixture
def people(storage):
    """Five known accounts and a ready made Authorization header for each. The password of every one is PASSWORD."""
    from tests import fixtures as fx
    out = {}
    out["admin"] = fx.add_user(storage, "hr-admin", "admin", name="Hira Admin")
    out["admin2"] = fx.add_user(storage, "hr-admin-2", "admin", name="Second Admin")
    out["hod"] = fx.add_user(storage, "hod-life", "hod", name="Hamid Life", companies=["IGI Life"])
    out["manager"] = fx.add_user(storage, "mgr-fin", "manager", name="Mina Finance",
                                 departments=[("IGI General", "Finance")])
    out["empty_manager"] = fx.add_user(storage, "mgr-none", "manager", name="Nobody Manager")
    out["empty_hod"] = fx.add_user(storage, "hod-none", "hod", name="Nobody Hod")
    out["inactive"] = fx.add_user(storage, "gone", "manager", name="Gone Person", active=False,
                                  departments=[("IGI General", "Finance")])
    for key, u in out.items():
        u["headers"] = bearer(u["id"], u["username"])
    return out


@pytest.fixture
def dataset(storage, today):
    """Six employees across two companies with ten days of attendance each (see tests/fixtures.py)."""
    from tests import fixtures as fx
    fx.seed_dataset(storage, today)
    return fx.DATASET
