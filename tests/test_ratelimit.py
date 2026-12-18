"""Rate limiting of sign-in, registration and password reset."""

import asyncio
import dataclasses
import logging

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402

from src.auth.service import AuthService  # noqa: E402
from src.config import ConfigError, Settings  # noqa: E402
from src.storage.sqlite_repository import SqliteAnalysisRepository  # noqa: E402
from src.storage.sqlite_users import SqliteUserRepository  # noqa: E402
from src.web.app import create_app  # noqa: E402
from src.web.ratelimit import SlidingWindowLimiter  # noqa: E402

GOOD = "correct horse battery"
ORIGIN = "http://localhost:8080"


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


# --- the limiter itself ------------------------------------------------------------------------

def test_the_limiter_allows_the_allowance_then_says_how_long_to_wait():
    clock = Clock()
    limiter = SlidingWindowLimiter(3, 60, clock=clock)

    assert [limiter.check("a") for _ in range(3)] == [0.0, 0.0, 0.0]
    clock.advance(10)
    wait = limiter.check("a")

    assert wait == pytest.approx(50.0)  # the oldest call leaves the window 50 s from now


def test_the_window_slides_and_keys_are_independent():
    clock = Clock()
    limiter = SlidingWindowLimiter(2, 60, clock=clock)
    limiter.check("a")
    clock.advance(30)
    limiter.check("a")
    assert limiter.check("a") > 0
    assert limiter.check("b") == 0.0  # another client is not affected

    clock.advance(31)  # the first call has left the window, the second has not

    assert limiter.check("a") == 0.0
    assert limiter.check("a") > 0


def test_a_refused_call_does_not_extend_the_wait():
    clock = Clock()
    limiter = SlidingWindowLimiter(1, 60, clock=clock)
    limiter.check("a")  # allowed at t=0
    for _ in range(100):  # hammering for 10 s while limited must not push the release time out
        assert limiter.check("a") > 0
        clock.advance(0.1)

    clock.advance(50.5)  # t = 60.5: the allowed call left the window at t = 60

    assert limiter.check("a") == 0.0  # if refusals had counted, the window would run to about t = 70


def test_memory_is_bounded_by_forgetting_the_least_recently_seen_client():
    limiter = SlidingWindowLimiter(1, 60, max_keys=100, clock=Clock())

    for number in range(10_000):
        limiter.check(("login", f"10.0.{number // 256}.{number % 256}"))

    assert limiter.tracked_keys() == 100


def test_the_total_number_of_remembered_calls_is_bounded_whatever_the_allowance():
    limiter = SlidingWindowLimiter(1000, 60, max_keys=10_000, max_events=5_000, clock=Clock())

    for client in range(50):  # 50 clients each using their full allowance of 1000 calls
        for _ in range(1000):
            limiter.check(("login", f"10.0.0.{client}"))

    assert limiter._total <= 5_000
    assert limiter._total == sum(len(v) for v in limiter._events.values())  # the count stays honest


def test_timestamps_stay_in_time_order_when_threads_call_at_once():
    import itertools
    import threading

    counter = itertools.count()
    limiter = SlidingWindowLimiter(100_000, 1e9, clock=lambda: float(next(counter)))

    def hammer():
        for _ in range(500):
            limiter.check("a")

    threads = [threading.Thread(target=hammer) for _ in range(8)]
    [th.start() for th in threads]
    [th.join() for th in threads]

    stamps = list(limiter._events["a"])
    assert stamps == sorted(stamps) and len(stamps) == 4000


@pytest.mark.parametrize("args", [(0, 60), (5, 0), (5, -1)])
def test_the_limiter_refuses_nonsense_settings(args):
    with pytest.raises(ValueError):
        SlidingWindowLimiter(*args)


def test_the_settings_are_validated_and_have_safe_defaults():
    defaults = Settings()
    assert (defaults.rate_limit_attempts, defaults.rate_limit_window_seconds) == (10, 60)
    custom = Settings.from_env({"BTLA_RATE_LIMIT_ATTEMPTS": "3", "BTLA_RATE_LIMIT_WINDOW_SECONDS": "5"})
    assert (custom.rate_limit_attempts, custom.rate_limit_window_seconds) == (3, 5)
    for name, bad in (("BTLA_RATE_LIMIT_ATTEMPTS", "0"), ("BTLA_RATE_LIMIT_ATTEMPTS", "many"),
                      ("BTLA_RATE_LIMIT_WINDOW_SECONDS", "0"), ("BTLA_RATE_LIMIT_WINDOW_SECONDS", "99999")):
        with pytest.raises(ConfigError):
            Settings.from_env({name: bad})


# --- over HTTP -----------------------------------------------------------------------------------

def build(tmp_path, attempts=3, clock=None, registration="closed", **kwargs):
    clock = clock or Clock()
    settings = dataclasses.replace(Settings(), auth_mode="required", db_path=str(tmp_path / "a.db"),
                                   registration=registration)
    store = SqliteAnalysisRepository(settings.db_path)
    service = AuthService(SqliteUserRepository(store), hash_cost=(1024, 8, 1))
    limiter = SlidingWindowLimiter(attempts, 60, clock=clock)
    app = create_app(settings, store=store, auth_service=service, rate_limiter=limiter)
    service.create_user("alice@example.com", GOOD)
    client = TestClient(app, base_url="http://localhost", **kwargs)
    return app, service, client, clock


def bad_login(client):
    return client.post("/api/auth/login", json={"email": "ghost@example.com", "password": "wrong password!"})


def test_the_call_after_the_allowance_is_refused_with_429_and_retry_after(tmp_path):
    _, _, client, clock = build(tmp_path, attempts=3)

    statuses = [bad_login(client).status_code for _ in range(3)]
    clock.advance(10)
    refused = bad_login(client)

    assert statuses == [401, 401, 401]
    assert refused.status_code == 429
    assert refused.json() == {"error": {
        "code": "rate_limited", "message": "Too many attempts. Please wait a moment and try again.",
        "details": {}}}
    assert refused.headers["retry-after"] == "50"  # the window is 60 s and 10 s have passed
    assert "no-store" in refused.headers["cache-control"]


def test_successful_logins_count_too_and_the_limit_lifts_when_the_window_passes(tmp_path):
    _, _, client, clock = build(tmp_path, attempts=2)

    for _ in range(2):
        assert client.post("/api/auth/login", json={"email": "alice@example.com", "password": GOOD}).status_code == 200
    assert client.post("/api/auth/login", json={"email": "alice@example.com", "password": GOOD}).status_code == 429

    clock.advance(61)

    assert client.post("/api/auth/login", json={"email": "alice@example.com", "password": GOOD}).status_code == 200


def test_each_group_has_its_own_allowance(tmp_path):
    _, _, client, _ = build(tmp_path, attempts=2)
    bad_login(client), bad_login(client)
    assert bad_login(client).status_code == 429

    register = client.post("/api/auth/register", json={"email": "x@example.com", "password": GOOD})
    reset = client.post("/api/auth/password-reset/request", json={"email": "x@example.com"})

    assert register.status_code == 403  # registration (closed) is answered, not rate limited
    assert reset.status_code == 501      # likewise the reset request (no mailer)


def test_the_two_reset_calls_share_one_allowance(tmp_path):
    _, _, client, _ = build(tmp_path, attempts=2)

    first = client.post("/api/auth/password-reset/request", json={"email": "alice@example.com"})
    second = client.post("/api/auth/password-reset/confirm", json={"token": "x" * 43, "new_password": GOOD})
    third = client.post("/api/auth/password-reset/request", json={"email": "alice@example.com"})

    assert (first.status_code, second.status_code, third.status_code) == (501, 400, 429)


def test_registration_is_limited_per_client(tmp_path):
    _, _, client, _ = build(tmp_path, attempts=2, registration="open")

    codes = [client.post("/api/auth/register", json={"email": f"n{i}@example.com", "password": GOOD}).status_code
             for i in range(3)]

    assert codes == [201, 201, 429]


def test_another_client_address_has_its_own_allowance(tmp_path):
    app, _, client, clock = build(tmp_path, attempts=2)
    other = TestClient(app, base_url="http://localhost", client=("203.0.113.9", 5555))
    bad_login(client), bad_login(client)
    assert bad_login(client).status_code == 429

    assert bad_login(other).status_code == 401


def test_a_forged_forwarded_for_header_does_not_get_a_fresh_allowance(tmp_path):
    _, _, client, _ = build(tmp_path, attempts=2)
    bad_login(client), bad_login(client)

    response = client.post("/api/auth/login", json={"email": "ghost@example.com", "password": "wrong password!"},
                           headers={"X-Forwarded-For": "198.51.100.7", "X-Real-IP": "198.51.100.8"})

    assert response.status_code == 429


def test_only_posts_to_the_limited_paths_are_limited(tmp_path):
    _, _, client, _ = build(tmp_path, attempts=1)
    bad_login(client)
    assert bad_login(client).status_code == 429

    assert client.get("/api/auth/config").status_code == 200
    assert client.get("/api/health").status_code == 200
    assert client.options("/api/auth/login", headers={
        "Origin": ORIGIN, "Access-Control-Request-Method": "POST"}).status_code == 200
    assert client.get("/api/auth/login").status_code in (401, 405)  # a GET is not counted or limited
    assert client.get("/api/results").status_code == 401


def test_a_limited_request_body_is_never_read(tmp_path):
    app, _, client, _ = build(tmp_path, attempts=1)
    bad_login(client)  # use up the allowance (same peer address as the raw call below)
    reads, sent = [], []

    async def receive():
        reads.append(1)
        raise AssertionError("a rate-limited request's body must not be read")

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
             "scheme": "http", "path": "/api/auth/login", "raw_path": b"/api/auth/login",
             "query_string": b"", "headers": [(b"host", b"localhost"), (b"content-length", b"2")],
             "client": ("testclient", 50000), "server": ("localhost", 80)}
    asyncio.run(asyncio.wait_for(app(scope, receive, send), timeout=5))  # a hang is a failure

    assert sent[0]["status"] == 429
    assert reads == []


def test_a_429_is_readable_from_an_allowed_origin_and_exposes_retry_after(tmp_path):
    _, _, client, _ = build(tmp_path, attempts=1)
    bad_login(client)

    response = client.post("/api/auth/login", json={"email": "a@b.cc", "password": "x" * 12},
                           headers={"Origin": ORIGIN})

    assert response.status_code == 429
    assert response.headers["access-control-allow-origin"] == ORIGIN
    assert "retry-after" in response.headers["access-control-expose-headers"].lower()


def test_the_limit_never_blocks_a_signed_in_user_from_using_the_app(tmp_path):
    _, service, client, _ = build(tmp_path, attempts=2)
    token = client.post("/api/auth/login", json={"email": "alice@example.com", "password": GOOD}).json()["token"]
    bad_login(client)
    assert bad_login(client).status_code == 429

    for _ in range(5):
        assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 200


def test_the_log_names_the_group_but_never_the_client_or_the_credentials(tmp_path, caplog):
    _, _, client, _ = build(tmp_path, attempts=1)
    with caplog.at_level(logging.DEBUG):
        client.post("/api/auth/login", json={"email": "alice@example.com", "password": "secret-password-1"})
        for _ in range(3):
            client.post("/api/auth/login", json={"email": "alice@example.com", "password": "secret-password-1"})

    lines = [r.getMessage() for r in caplog.records if "Rate limit" in r.getMessage()]
    assert len(lines) == 1 and "login" in lines[0]  # once, not once per refused call
    for secret in ("testclient", "alice@example.com", "secret-password-1"):
        assert secret not in caplog.text


def test_with_accounts_off_nothing_is_rate_limited_and_the_routes_do_not_exist():
    client = TestClient(create_app(Settings()), base_url="http://localhost")

    assert [client.post("/api/auth/login", json={"email": "a@b.cc", "password": "x" * 12}).status_code
            for _ in range(15)] == [404] * 15
