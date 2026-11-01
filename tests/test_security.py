"""Response security headers and the per IP rate limit that wraps every route."""
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.config import Settings
from app.middleware.rate_limit import RateLimitMiddleware, SlidingWindowLimiter
from app.middleware.security_headers import SECURITY_HEADERS, SecurityHeadersMiddleware


def mini_app(*middleware, limiter=None):
    app = FastAPI()

    @app.get("/ok")
    def ok():
        return {"ok": True}

    @app.post("/post")
    def post():
        return {"ok": True}

    @app.get("/api/health")
    def health():
        return {"status": "ok"}

    @app.get("/denied")
    def denied():
        raise HTTPException(403, "no")

    for m in middleware:
        if m is RateLimitMiddleware:
            app.add_middleware(m, limiter=limiter)
        else:
            app.add_middleware(m)
    client = TestClient(app, raise_server_exceptions=False)
    client.limiter = limiter
    return client


@pytest.fixture
def clock():
    """The time the limiter sees. `clock[0]` is the current time in seconds; advance it by hand."""
    return [1_800_000_000.0]


def limited(clock, limit=120, window=60):
    """A tiny app behind a rate limiter whose clock is under the test's control."""
    return mini_app(RateLimitMiddleware, limiter=SlidingWindowLimiter(limit, window, now=lambda: clock[0]))


EXPECTED_HEADERS = {
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "strict-origin-when-cross-origin",
    "content-security-policy": "default-src 'none'; frame-ancestors 'none'",
    "strict-transport-security": "max-age=63072000; includeSubDomains",
    "cache-control": "no-store",
    "permissions-policy": "camera=(), microphone=(), geolocation=(), payment=()",
}


class TestSecurityHeaders:
    def test_the_constant_and_the_expectations_agree(self):
        assert {k.lower(): v for k, v in SECURITY_HEADERS.items()} == EXPECTED_HEADERS

    def test_every_header_is_set_on_a_normal_response(self):
        r = mini_app(SecurityHeadersMiddleware).get("/ok")
        for name, value in EXPECTED_HEADERS.items():
            assert r.headers[name] == value

    def test_they_are_set_on_errors_and_on_other_methods_too(self):
        c = mini_app(SecurityHeadersMiddleware)
        for r in (c.get("/denied"), c.get("/missing"), c.post("/post"), c.delete("/ok")):
            for name, value in EXPECTED_HEADERS.items():
                assert r.headers[name] == value, (r.status_code, name)

    def test_the_body_is_not_changed(self):
        assert mini_app(SecurityHeadersMiddleware).get("/ok").json() == {"ok": True}

    def test_the_policy_forbids_framing_and_loading_anything(self):
        csp = mini_app(SecurityHeadersMiddleware).get("/ok").headers["content-security-policy"]
        assert "default-src 'none'" in csp and "frame-ancestors 'none'" in csp

    def test_hsts_lasts_two_years_and_covers_subdomains(self):
        hsts = mini_app(SecurityHeadersMiddleware).get("/ok").headers["strict-transport-security"]
        assert "max-age=63072000" in hsts and "includeSubDomains" in hsts

    def test_the_real_app_sends_them_on_its_own_routes(self, client, people):
        for r in (client.get("/api/health"), client.get("/api/me"), client.get("/api/me", headers=people["admin"]["headers"])):
            for name, value in EXPECTED_HEADERS.items():
                assert r.headers[name] == value


class TestRateLimit:
    def test_the_defaults_are_300_per_session_and_2000_per_address_each_minute(self):
        settings = Settings()
        assert (settings.rate_limit_requests, settings.rate_limit_ip_requests, settings.rate_limit_window_seconds) == (300, 2000, 60)

    def test_the_limits_can_be_set_from_the_environment(self):
        s = Settings.from_env({"RATE_LIMIT_PER_SESSION": "50", "RATE_LIMIT_PER_IP": "400"})
        assert (s.rate_limit_requests, s.rate_limit_ip_requests) == (50, 400)

    def test_the_first_120_requests_pass_and_the_121st_is_refused(self, clock):
        c = limited(clock)
        assert all(c.get("/ok").status_code == 200 for _ in range(120))
        r = c.get("/ok")
        assert r.status_code == 429
        assert r.json() == {"detail": "Too many requests. Please slow down and try again shortly."}
        assert r.headers["retry-after"] == "60"

    def test_every_route_and_method_counts_toward_the_same_limit(self, clock):
        c = limited(clock)
        for i in range(120):
            c.get("/ok") if i % 2 else c.post("/post")
        assert c.get("/denied").status_code == 429

    def test_the_health_check_is_never_limited_and_never_counted(self, clock):
        c = limited(clock)
        assert all(c.get("/api/health").status_code == 200 for _ in range(500))
        assert all(c.get("/ok").status_code == 200 for _ in range(120))
        assert c.get("/ok").status_code == 429
        assert c.get("/api/health").status_code == 200      # still answers while everything else is limited

    def test_a_minute_of_quiet_lets_the_client_back_in(self, clock):
        c = limited(clock)
        for _ in range(121):
            c.get("/ok")
        clock[0] += 61
        assert c.get("/ok").status_code == 200

    def test_the_window_slides_rather_than_resetting_on_the_minute(self, clock):
        c = limited(clock)
        for _ in range(60):
            c.get("/ok")
        clock[0] += 30
        for _ in range(60):
            c.get("/ok")
        assert c.get("/ok").status_code == 429       # 121 within the last 60 seconds
        clock[0] += 31                               # the first 60 are now older than a minute
        assert c.get("/ok").status_code == 200

    def test_a_request_exactly_a_minute_old_no_longer_counts(self, clock):
        c = limited(clock)
        for _ in range(120):
            c.get("/ok")
        clock[0] += 60
        assert c.get("/ok").status_code == 200

    def test_refused_requests_are_counted_in_the_log_but_expire_like_any_other(self, clock):
        c = limited(clock)
        for _ in range(121):
            c.get("/ok")
        clock[0] += 30
        assert c.get("/ok").status_code == 429
        assert len(c.limiter._hits["testclient"]) == 122      # the refused request was recorded
        clock[0] += 31                                              # the first 121 are now a minute old
        assert c.get("/ok").status_code == 200
        assert len(c.limiter._hits["testclient"]) == 2

    def test_continuous_hammering_keeps_the_block_in_place(self, clock):
        c = limited(clock)
        for _ in range(121):
            c.get("/ok")
        for _ in range(5):
            clock[0] += 30
            for _ in range(121):
                assert c.get("/ok").status_code == 429

    def test_each_client_address_has_its_own_budget(self, clock):
        c = limited(clock)
        for _ in range(121):
            c.get("/ok", headers={"x-forwarded-for": "203.0.113.1"})
        assert c.get("/ok", headers={"x-forwarded-for": "203.0.113.1"}).status_code == 429
        assert c.get("/ok", headers={"x-forwarded-for": "203.0.113.2"}).status_code == 200

    def test_the_address_the_proxy_appended_is_the_client_and_it_is_trimmed(self, clock):
        c = limited(clock)
        for i in range(121):
            c.get("/ok", headers={"x-forwarded-for": f"  6.6.6.{i} , 203.0.113.1 "})
        assert c.get("/ok", headers={"x-forwarded-for": "203.0.113.1"}).status_code == 429

    def test_inventing_a_new_forwarded_address_each_time_does_not_dodge_the_limit(self, clock):
        c = limited(clock)
        for i in range(121):
            c.get("/ok", headers={"x-forwarded-for": f"6.6.6.{i % 250}, 203.0.113.1"})
        assert c.get("/ok", headers={"x-forwarded-for": "7.7.7.7, 203.0.113.1"}).status_code == 429

    def test_without_a_forwarded_header_the_connection_address_is_used(self, clock):
        c = limited(clock)
        for _ in range(121):
            c.get("/ok")
        assert c.get("/ok").status_code == 429
        assert set(c.limiter._hits) == {"testclient"}

    def test_old_entries_are_dropped_from_the_log_as_the_client_comes_back(self, clock):
        c = limited(clock)
        for _ in range(50):
            c.get("/ok")
        clock[0] += 120
        c.get("/ok")
        assert len(c.limiter._hits["testclient"]) == 1

    def test_a_refusal_is_logged(self, clock, caplog):
        import logging
        c = limited(clock)
        with caplog.at_level(logging.WARNING, logger="security"):
            for _ in range(121):
                c.get("/ok")
        assert "Rate limit exceeded for testclient on /ok" in caplog.text

    def test_the_real_app_is_limited_too_but_still_answers_its_health_check(self, client, container):
        container.rate_limiter.limit = 120
        for _ in range(120):
            client.get("/api/me")
        assert client.get("/api/me").status_code == 429
        assert client.get("/api/health").status_code == 200

    def test_a_refusal_from_the_real_app_can_still_be_read_by_the_browser(self, client, container):
        container.rate_limiter.limit = 120
        for _ in range(121):
            client.get("/api/me", headers={"Origin": "http://localhost:5173"})
        r = client.get("/api/me", headers={"Origin": "http://localhost:5173"})
        assert r.status_code == 429 and "access-control-allow-origin" in r.headers

    def test_the_login_lockout_and_the_rate_limit_are_separate(self, client, people):
        for _ in range(4):
            assert client.post("/api/auth/login", json={"username": "hr-admin", "password": "bad"}).status_code == 401
        assert client.get("/api/health").status_code == 200


class TestSlidingWindowLimiter:
    """The limiter on its own, with no web app around it."""

    def make(self, clock, limit=3, window=10):
        return SlidingWindowLimiter(limit, window, now=lambda: clock[0])

    def test_allows_up_to_the_limit_then_refuses(self, clock):
        lim = self.make(clock)
        assert [lim.hit("a") for _ in range(5)] == [True, True, True, False, False]

    def test_each_key_has_its_own_budget(self, clock):
        lim = self.make(clock, limit=1)
        assert lim.hit("a") and lim.hit("b") and not lim.hit("a")

    def test_the_window_slides(self, clock):
        lim = self.make(clock, limit=2, window=10)
        lim.hit("a")                       # t=0
        clock[0] += 6
        lim.hit("a")                       # t=6: that is two inside the window, the limit
        clock[0] += 5                      # t=11: the t=0 hit has aged out, the t=6 one has not
        assert lim.hit("a")                # t=6 and t=11
        assert not lim.hit("a")            # a third inside the window

    def test_a_refused_hit_still_counts_so_hammering_keeps_the_block(self, clock):
        lim = self.make(clock, limit=1, window=10)
        assert lim.hit("a") and not lim.hit("a")
        clock[0] += 6
        assert not lim.hit("a")            # the refused hit at t=0 is still inside the window
        clock[0] += 5
        assert not lim.hit("a")            # and so is the one at t=6

    def test_reset_clears_everything(self, clock):
        lim = self.make(clock, limit=1)
        lim.hit("a")
        lim.reset()
        assert lim.hit("a")

    def test_idle_clients_are_forgotten_once_the_table_is_large(self, clock):
        lim = self.make(clock, limit=5, window=10)
        for i in range(1100):
            lim.hit(f"ip-{i}")
        assert len(lim._hits) >= 1024
        clock[0] += 11                    # every one of them is now idle
        lim.hit("fresh")
        assert set(lim._hits) == {"fresh"}

    def test_the_table_does_not_grow_for_a_small_number_of_clients(self, clock):
        lim = self.make(clock)
        for i in range(10):
            lim.hit(f"ip-{i}")
        assert len(lim._hits) == 10


class TestPerSessionLimit:
    """People in one office share an address, so each signed-in session has its own budget."""

    def app(self, clock, per_session=3, per_ip=50):
        ip = SlidingWindowLimiter(per_ip, 60, now=lambda: clock[0])
        session = SlidingWindowLimiter(per_session, 60, now=lambda: clock[0])
        app = FastAPI()

        @app.get("/ok")
        def ok():
            return {"ok": True}

        @app.get("/api/health")
        def health():
            return {"status": "ok"}

        app.add_middleware(RateLimitMiddleware, limiter=ip, session_limiter=session)
        return TestClient(app, raise_server_exceptions=False)

    def test_one_session_is_stopped_at_its_own_limit(self, clock):
        c = self.app(clock)
        codes = [c.get("/ok", headers={"authorization": "Bearer one"}).status_code for _ in range(5)]
        assert codes == [200, 200, 200, 429, 429]

    def test_another_session_behind_the_same_address_is_not_affected(self, clock):
        c = self.app(clock)
        for _ in range(5):
            c.get("/ok", headers={"authorization": "Bearer one"})
        assert c.get("/ok", headers={"authorization": "Bearer two"}).status_code == 200

    def test_many_sessions_from_one_address_each_keep_their_budget(self, clock):
        c = self.app(clock, per_session=3, per_ip=100)
        for user in range(30):
            for _ in range(3):
                assert c.get("/ok", headers={"authorization": f"Bearer user{user}"}).status_code == 200

    def test_inventing_tokens_to_dodge_the_session_limit_is_stopped_by_the_address_limit(self, clock):
        c = self.app(clock, per_session=3, per_ip=20)
        codes = [c.get("/ok", headers={"authorization": f"Bearer fake{i}"}).status_code for i in range(30)]
        assert codes.count(200) == 20 and codes[-1] == 429

    def test_requests_without_a_session_only_count_against_the_address(self, clock):
        c = self.app(clock, per_session=1, per_ip=5)
        assert [c.get("/ok").status_code for _ in range(6)] == [200] * 5 + [429]

    def test_the_session_budget_comes_back_after_the_window(self, clock):
        c = self.app(clock)
        for _ in range(4):
            c.get("/ok", headers={"authorization": "Bearer one"})
        clock[0] += 61
        assert c.get("/ok", headers={"authorization": "Bearer one"}).status_code == 200

    def test_the_health_check_is_still_free(self, clock):
        c = self.app(clock, per_session=1, per_ip=1)
        assert all(c.get("/api/health", headers={"authorization": "Bearer one"}).status_code == 200 for _ in range(20))

    def test_the_token_itself_is_never_stored(self, clock):
        c = self.app(clock)
        c.get("/ok", headers={"authorization": "Bearer super-secret-token"})
        limiter = c.app.user_middleware[0].kwargs["session_limiter"]
        assert all("super-secret-token" not in key for key in limiter._hits)
