"""
Shared fixtures. The app reads DATABASE_URL when `db` is imported and JWT_SECRET when a token is signed, so
the settings are put in the environment here BEFORE anything from the app is imported.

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
import time
import types
from pathlib import Path
from urllib.parse import urlparse

_TEST_DB = os.environ.get("TEST_DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/attendance_test")
_parsed = urlparse(_TEST_DB)
_HOSTED = ("supabase", "railway", "rlwy", "render.com", "amazonaws", "neon.tech", "herokuapp")
if any(h in (_parsed.hostname or "") for h in _HOSTED) or "test" not in _parsed.path.lower():
    raise SystemExit(f"Refusing to run: TEST_DATABASE_URL must point at a throwaway database whose name contains "
                     f"'test' (every test empties the tables). Got host={_parsed.hostname!r} db={_parsed.path!r}.")

JWT_SECRET = "test-secret-test-secret-test-secret-test-secret-1234"

os.environ["DATABASE_URL"] = _TEST_DB
os.environ["JWT_SECRET"] = JWT_SECRET
os.environ["TOKEN_EXPIRE_HOURS"] = "12"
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
    payload = {"sub": username, "uid": uid, "exp": exp, **claims}
    payload = {k: v for k, v in payload.items() if v is not None}
    return jwt.encode(payload, secret, algorithm=alg, headers=headers)


def bearer(uid, username="someone", **kw) -> dict:
    return {"Authorization": f"Bearer {make_token(uid, username, **kw)}"}


# ---------------------------------------------------------------------------------------------------------------
# Freezing "today"
# ---------------------------------------------------------------------------------------------------------------
def freeze_today(monkeypatch, iso=FROZEN_TODAY) -> datetime.date:
    """Make analytics_core and periods see `iso` as today. Only those two modules read today's date."""
    import analytics_core
    import periods
    frozen = datetime.date.fromisoformat(iso)
    fake_date = type("FrozenDate", (datetime.date,), {"today": classmethod(lambda cls: frozen)})
    shim = types.SimpleNamespace(date=fake_date, timedelta=datetime.timedelta, datetime=datetime.datetime,
                                 time=datetime.time, timezone=datetime.timezone)
    monkeypatch.setattr(periods, "datetime", shim)
    monkeypatch.setattr(analytics_core, "datetime", shim)
    return frozen


# ---------------------------------------------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------------------------------------------
_schema_ready = False

ALL_TABLES = ("user_department_access, user_company_access, users, attendance, upload_batches, employees")


@pytest.fixture(autouse=True)
def fast_bcrypt(request, monkeypatch):
    """bcrypt at its production work factor takes a quarter of a second per hash, which adds up over hundreds of
    tests. Hash with 4 rounds here (the format and the verification are the same) unless a test asks otherwise."""
    if request.node.get_closest_marker("real_bcrypt"):
        return
    import auth
    real = bcrypt.gensalt
    monkeypatch.setattr(auth.bcrypt, "gensalt", lambda rounds=4, prefix=b"2b": real(rounds=4, prefix=prefix))


@pytest.fixture(autouse=True)
def fresh_limiters():
    """The login lockout and the per IP rate limit are kept in process memory: start every test with them empty."""
    import auth
    import security
    auth._failed_attempts.clear()
    security._request_log.clear()
    yield
    auth._failed_attempts.clear()
    security._request_log.clear()


@pytest.fixture
def storage():
    """An empty database (tables emptied, ids restarted)."""
    global _schema_ready
    import db
    if not _schema_ready:
        db.init_db()
        _schema_ready = True
    with db.get_conn() as conn:
        conn.execute(f"TRUNCATE {ALL_TABLES} RESTART IDENTITY CASCADE")
    return db


@pytest.fixture
def today(monkeypatch):
    return freeze_today(monkeypatch)


@pytest.fixture
def client(storage, today):
    """A test client for the real app on an empty database, with today frozen."""
    from fastapi.testclient import TestClient
    import main
    with TestClient(main.app, raise_server_exceptions=False) as c:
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
