"""How application errors become HTTP answers, and the small shared building blocks."""
import datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.errors import register_exception_handlers
from app.core.clock import FixedClock, SystemClock
from app.core.database import DatabaseBusyError
from app.exceptions import (AppError, AuthenticationError, BadRequestError, ConflictError, InvalidExportError,
                            NotFoundError, PermissionDeniedError, TooManyRequestsError)


def app_raising(exc):
    app = FastAPI()
    register_exception_handlers(app)

    @app.get("/x")
    def x():
        raise exc
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize("error, status", [
    (BadRequestError, 400), (AuthenticationError, 401), (PermissionDeniedError, 403),
    (NotFoundError, 404), (ConflictError, 409), (TooManyRequestsError, 429),
])
def test_each_error_has_its_http_status_and_the_detail_body(error, status):
    r = app_raising(error("nope")).get("/x")
    assert r.status_code == status and r.json() == {"detail": "nope"}


def test_headers_travel_with_the_error():
    r = app_raising(TooManyRequestsError("slow down", headers={"Retry-After": "30"})).get("/x")
    assert r.status_code == 429 and r.headers["retry-after"] == "30"


def test_an_error_without_headers_adds_none():
    assert "retry-after" not in app_raising(BadRequestError("x")).get("/x").headers


def test_every_error_is_an_app_error_and_keeps_its_message():
    e = NotFoundError("gone")
    assert isinstance(e, AppError) and str(e) == "gone" and e.detail == "gone" and e.headers == {}


def test_a_bad_spreadsheet_is_both_a_bad_request_and_a_value_error():
    e = InvalidExportError("bad file")
    assert isinstance(e, BadRequestError) and isinstance(e, ValueError) and e.status_code == 400


def test_an_exhausted_connection_pool_is_a_503_that_says_to_retry():
    r = app_raising(DatabaseBusyError("All database connections are busy. Please try again shortly.")).get("/x")
    assert r.status_code == 503 and r.headers["retry-after"] == "5"
    assert r.json() == {"detail": "All database connections are busy. Please try again shortly."}


class TestClocks:
    def test_the_system_clock_is_the_real_date_and_time(self):
        c = SystemClock()
        assert isinstance(c.today(), datetime.date) and not isinstance(c.today(), datetime.datetime)
        assert abs((c.now() - datetime.datetime.now()).total_seconds()) < 5

    def test_a_fixed_clock_stands_still(self):
        c = FixedClock("2026-10-26")
        assert c.today() == datetime.date(2026, 10, 26)
        assert c.now() == datetime.datetime(2026, 10, 26, 12, 0)
        assert c.today() == c.today()

    def test_a_fixed_clock_takes_a_date_object_and_an_exact_moment(self):
        moment = datetime.datetime(2026, 1, 2, 3, 4, 5)
        c = FixedClock(datetime.date(2026, 1, 2), now=moment)
        assert c.today() == datetime.date(2026, 1, 2) and c.now() == moment
