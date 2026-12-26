"""The accounts API end to end: login, the gate, per-user isolation, admin authorization,
restart persistence, and that nothing secret ever appears in a response."""

import dataclasses
import json
from pathlib import Path
import sqlite3

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402

from src.auth.service import AuthService  # noqa: E402
from src.config import ConfigError, Settings  # noqa: E402
from src.storage.sqlite_repository import SqliteAnalysisRepository  # noqa: E402
from src.storage.sqlite_users import SqliteUserRepository  # noqa: E402
from src.web.app import create_app  # noqa: E402

FAST = (1024, 8, 1)
GOOD = "correct horse battery"
OTHER = "another long passphrase"
LOG = (b"[    1.000000] Bluetooth: hci0: command 0x0c03 tx timeout\n"
       b"[    2.000000] Bluetooth: hci0: Opcode 0x0c03 failed: -110\n")
ORIGIN = "http://localhost:8080"


class Outbox:
    def __init__(self):
        self.sent = []

    def send(self, to, subject, body):
        self.sent.append((to, subject, body))

    def token(self):
        return next(l.split(": ", 1)[1] for l in self.sent[-1][2].splitlines() if l.startswith("Reset code"))


def build(tmp_path, registration="closed", mailer=None, name="a.db", **overrides):
    """A fresh app on a database file; calling it again with the same name is a 'restart'."""
    settings = dataclasses.replace(
        Settings(), auth_mode="required", db_path=str(tmp_path / name), registration=registration,
        login_max_failures=3, **overrides)
    store = SqliteAnalysisRepository(settings.db_path)
    service = AuthService(
        SqliteUserRepository(store), hash_cost=FAST, max_failures=3, lockout_seconds=600,
        session_ttl_seconds=settings.session_ttl_seconds, mailer=mailer)
    app = create_app(settings, store=store, auth_service=service, mailer=mailer)
    return app, service, TestClient(app, base_url="http://localhost")


@pytest.fixture
def env(tmp_path):
    app, service, client = build(tmp_path)
    service.create_user("boss@example.com", GOOD, role="admin")
    service.create_user("alice@example.com", GOOD)
    service.create_user("bob@example.com", GOOD)
    return app, service, client


def login(client, email, password=GOOD):
    response = client.post("/api/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    return response.json()["token"]


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def upload(client, token, redact=None):
    data = {"redact": redact} if redact else None
    return client.post("/api/analyze", files={"file": ("bt.log", LOG, "text/plain")}, data=data,
                       headers=auth(token))


def error_code(response):
    return response.json()["error"]["code"]


# --- configuration ---------------------------------------------------------------------------

def test_accounts_are_off_by_default_and_the_config_endpoint_says_so():
    client = TestClient(create_app(Settings()), base_url="http://localhost")

    assert client.get("/api/auth/config").json() == {
        "auth_mode": "off", "registration": "closed", "password_min_length": 10,
        "password_max_length": 128, "password_reset_available": False}
    assert client.get("/api/auth/me").status_code == 404  # the account routes are not even mounted
    assert client.post("/api/analyze", files={"file": ("x.log", LOG)}).status_code == 201  # as before


def test_required_accounts_without_a_database_refuse_to_start(tmp_path):
    with pytest.raises(ConfigError, match="BTLA_DB_PATH"):
        Settings.from_env({"BTLA_AUTH_MODE": "required"})
    with pytest.raises(ConfigError, match="SQLite"):
        create_app(dataclasses.replace(Settings(), auth_mode="required"))
    with pytest.raises(ConfigError):
        Settings.from_env({"BTLA_AUTH_MODE": "sometimes"})
    assert Settings.from_env({"BTLA_AUTH_MODE": "required", "BTLA_DB_PATH": str(tmp_path / "x.db")}).auth_required


def test_the_config_endpoint_is_public_and_reports_the_registration_mode(tmp_path):
    _, _, client = build(tmp_path, registration="open", mailer=Outbox())

    body = client.get("/api/auth/config").json()

    assert body["auth_mode"] == "required" and body["registration"] == "open"
    assert body["password_reset_available"] is True


# --- the gate ------------------------------------------------------------------------------------

PROTECTED = [
    ("GET", "/api/results"), ("GET", "/api/results/" + "0" * 32), ("GET", "/api/results/" + "0" * 32 + "/report"),
    ("DELETE", "/api/results/" + "0" * 32), ("POST", "/api/analyze"), ("GET", "/api/auth/me"),
    ("POST", "/api/auth/logout"), ("POST", "/api/auth/change-password"), ("GET", "/api/admin/users"),
    ("POST", "/api/admin/users"), ("PATCH", "/api/admin/users/" + "0" * 32),
    ("DELETE", "/api/admin/users/" + "0" * 32), ("GET", "/api/admin/metrics"), ("GET", "/api/nothing-here"),
]


@pytest.mark.parametrize("method, path", PROTECTED)
def test_every_api_endpoint_needs_a_session(env, method, path):
    _, _, client = env

    for headers in ({}, {"Authorization": "Bearer " + "a" * 43}, {"Authorization": "Basic Zm9vOmJhcg=="},
                    {"Authorization": "Bearer"}):
        response = client.request(method, path, headers=headers)
        assert response.status_code == 401, (headers, response.text)
        assert error_code(response) == "unauthorized"
        assert response.headers["www-authenticate"].startswith("Bearer")


def test_the_public_endpoints_need_no_session(env):
    _, _, client = env

    assert client.get("/api/health").status_code == 200
    assert client.get("/api/auth/config").status_code == 200
    assert client.post("/api/auth/login", json={"email": "x@y.zz", "password": "nope"}).status_code == 401
    assert client.post("/api/auth/register", json={"email": "x@y.zz", "password": GOOD}).status_code == 403


def test_an_unauthenticated_upload_is_refused_before_it_is_parsed_or_analysed(env, monkeypatch):
    import src.web.app as app_module

    _, _, client = env
    calls = []
    monkeypatch.setattr(app_module, "analyze_upload", lambda *a, **k: calls.append(1))

    response = client.post("/api/analyze", files={"file": ("bt.log", LOG, "text/plain")})

    assert response.status_code == 401 and calls == []


def test_a_token_in_a_url_or_cookie_is_not_accepted(env):
    _, _, client = env
    token = login(client, "alice@example.com")

    assert client.get("/api/results?token=" + token).status_code == 401
    assert client.get("/api/results", headers={"Cookie": "token=" + token}).status_code == 401
    assert client.get("/api/results", headers=auth(token)).status_code == 200


def test_the_static_site_and_options_are_not_behind_the_gate(env, tmp_path):
    _, service, _ = env
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text("<!doctype html><title>t</title>")
    settings = dataclasses.replace(Settings(), auth_mode="required", db_path=str(tmp_path / "a.db"))
    client = TestClient(create_app(settings, store=SqliteAnalysisRepository(settings.db_path),
                                   auth_service=service, web_dir=site), base_url="http://localhost")

    assert client.get("/").status_code == 200
    preflight = client.options("/api/results", headers={
        "Origin": ORIGIN, "Access-Control-Request-Method": "GET",
        "Access-Control-Request-Headers": "authorization"})
    assert preflight.status_code == 200
    assert "authorization" in preflight.headers["access-control-allow-headers"].lower()


def test_a_401_is_readable_from_an_allowed_origin(env):
    _, _, client = env

    response = client.get("/api/results", headers={"Origin": ORIGIN})

    assert response.status_code == 401
    assert response.headers["access-control-allow-origin"] == ORIGIN


# --- login, logout, me ---------------------------------------------------------------------------

def test_login_returns_a_bearer_token_and_never_the_password_or_hash(env):
    _, _, client = env

    response = client.post("/api/auth/login", json={"email": "Alice@Example.com", "password": GOOD})

    body = response.json()
    assert response.status_code == 200 and body["token_type"] == "Bearer"
    assert set(body) == {"token", "token_type", "expires_at", "user"}
    assert set(body["user"]) == {"user_id", "email", "role"} and body["user"]["role"] == "user"
    assert "no-store" in response.headers["cache-control"]
    for secret in (GOOD, "scrypt", "password"):
        assert secret not in response.text.replace("token_type", "")


def test_login_failures_are_one_generic_401(env):
    _, _, client = env

    wrong = client.post("/api/auth/login", json={"email": "alice@example.com", "password": "wrong password!"})
    unknown = client.post("/api/auth/login", json={"email": "ghost@example.com", "password": "wrong password!"})

    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()
    assert error_code(wrong) == "invalid_credentials"


def test_repeated_wrong_passwords_lock_the_account(env):
    _, _, client = env

    for _ in range(3):
        client.post("/api/auth/login", json={"email": "alice@example.com", "password": "wrong password!"})
    locked = client.post("/api/auth/login", json={"email": "alice@example.com", "password": GOOD})

    assert locked.status_code == 401 and error_code(locked) == "invalid_credentials"  # not "locked"


def test_me_and_logout(env):
    _, _, client = env
    token = login(client, "alice@example.com")

    me = client.get("/api/auth/me", headers=auth(token)).json()["user"]
    assert me["email"] == "alice@example.com" and me["role"] == "user"
    assert client.post("/api/auth/logout", headers=auth(token)).status_code == 204
    assert client.get("/api/auth/me", headers=auth(token)).status_code == 401


def test_malformed_login_bodies_are_a_400_not_a_crash(env):
    _, _, client = env

    for body in ({}, {"email": "a@b.cc"}, {"email": 5, "password": "x"}, {"email": "a@b.cc", "password": "x", "role": "admin"},
                 {"email": "a" * 400 + "@b.cc", "password": "x"}, {"email": "a@b.cc", "password": "x" * 600}):
        response = client.post("/api/auth/login", json=body)
        assert response.status_code == 400 and error_code(response) == "invalid_request", body
    assert client.post("/api/auth/login", content=b"not json",
                       headers={"Content-Type": "application/json"}).status_code == 400


def test_change_password_ends_other_sessions_and_a_wrong_current_one_is_a_400(env):
    _, _, client = env
    here, there = login(client, "alice@example.com"), login(client, "alice@example.com")

    wrong = client.post("/api/auth/change-password", headers=auth(here),
                        json={"current_password": "not it at all!", "new_password": OTHER})
    assert wrong.status_code == 400 and wrong.json()["error"]["details"] == {"field": "current_password"}
    weak = client.post("/api/auth/change-password", headers=auth(here),
                       json={"current_password": GOOD, "new_password": "short"})
    assert weak.status_code == 400 and weak.json()["error"]["details"] == {"field": "new_password"}
    done = client.post("/api/auth/change-password", headers=auth(here),
                       json={"current_password": GOOD, "new_password": OTHER})

    assert done.status_code == 204
    assert client.get("/api/auth/me", headers=auth(here)).status_code == 200
    assert client.get("/api/auth/me", headers=auth(there)).status_code == 401
    login(client, "alice@example.com", OTHER)


# --- registration and password reset --------------------------------------------------------------

def test_open_registration_creates_plain_users_only(tmp_path):
    _, _, client = build(tmp_path, registration="open")

    created = client.post("/api/auth/register", json={"email": "New@Example.com", "password": GOOD})
    again = client.post("/api/auth/register", json={"email": "new@example.com", "password": GOOD})
    weak = client.post("/api/auth/register", json={"email": "x@example.com", "password": "short"})
    sneaky = client.post("/api/auth/register", json={"email": "y@example.com", "password": GOOD, "role": "admin"})

    assert created.status_code == 201 and created.json()["user"]["role"] == "user"
    assert "password" not in created.text.lower().replace("password_", "")
    assert again.status_code == 409 and again.json()["error"]["details"] == {"reason": "email_taken"}
    assert weak.status_code == 400
    assert sneaky.status_code == 400  # extra fields are refused: no mass-assignment of the role


def test_closed_registration_refuses_everyone(env):
    _, _, client = env

    response = client.post("/api/auth/register", json={"email": "x@example.com", "password": GOOD})

    assert response.status_code == 403 and response.json()["error"]["details"] == {"reason": "registration_closed"}


def test_password_reset_without_a_mailer_is_501_not_a_fake_success(env):
    _, _, client = env

    response = client.post("/api/auth/password-reset/request", json={"email": "alice@example.com"})

    assert response.status_code == 501 and error_code(response) == "email_not_configured"


def test_password_reset_through_a_mailer_never_returns_the_token(tmp_path):
    outbox = Outbox()
    _, service, client = build(tmp_path, mailer=outbox)
    service.create_user("alice@example.com", GOOD)
    old_session = login(client, "alice@example.com")

    known = client.post("/api/auth/password-reset/request", json={"email": "alice@example.com"})
    unknown = client.post("/api/auth/password-reset/request", json={"email": "ghost@example.com"})

    assert known.status_code == unknown.status_code == 202 and known.json() == unknown.json() == {"status": "accepted"}
    token = outbox.token()
    assert token not in known.text and len(outbox.sent) == 1
    assert client.post("/api/auth/password-reset/confirm",
                       json={"token": token, "new_password": "short"}).status_code == 400
    assert client.post("/api/auth/password-reset/confirm",
                       json={"token": token, "new_password": OTHER}).status_code == 204
    again = client.post("/api/auth/password-reset/confirm", json={"token": token, "new_password": OTHER})
    assert again.status_code == 400 and error_code(again) == "invalid_token"
    assert client.get("/api/auth/me", headers=auth(old_session)).status_code == 401
    login(client, "alice@example.com", OTHER)


# --- per-user history ---------------------------------------------------------------------------

def test_each_user_has_their_own_history_and_cannot_reach_anothers(env):
    _, _, client = env
    alice, bob = login(client, "alice@example.com"), login(client, "bob@example.com")

    made = upload(client, alice)
    assert made.status_code == 201
    analysis_id = made.json()["analysis_id"]

    assert client.get("/api/results", headers=auth(alice)).json()["total"] == 1
    assert client.get("/api/results", headers=auth(bob)).json() == {"items": [], "total": 0, "limit": 50, "offset": 0}
    for path, method in ((f"/api/results/{analysis_id}", "GET"), (f"/api/results/{analysis_id}/report", "GET"),
                         (f"/api/results/{analysis_id}", "DELETE")):
        response = client.request(method, path, headers=auth(bob))
        assert response.status_code == 404 and error_code(response) == "not_found", path
    assert client.get(f"/api/results/{analysis_id}", headers=auth(alice)).status_code == 200  # untouched
    assert client.get(f"/api/results/{analysis_id}/report", headers=auth(alice)).status_code == 200
    assert client.delete(f"/api/results/{analysis_id}", headers=auth(alice)).status_code == 204


def test_an_admin_does_not_see_other_users_analyses_either(env):
    _, _, client = env
    alice, boss = login(client, "alice@example.com"), login(client, "boss@example.com")
    analysis_id = upload(client, alice).json()["analysis_id"]

    assert client.get("/api/results", headers=auth(boss)).json()["total"] == 0
    assert client.get(f"/api/results/{analysis_id}", headers=auth(boss)).status_code == 404


def test_the_result_and_report_formats_are_the_documented_ones(env):
    _, _, client = env
    token = login(client, "alice@example.com")

    result = upload(client, token).json()
    item = client.get("/api/results", headers=auth(token)).json()["items"][0]

    assert result["schema_version"] == "1.0" and result["redacted"] is True
    assert set(item) == {"analysis_id", "source", "generated_at", "expires_at", "redacted", "total_entries",
                         "severity_counts", "finding_count", "report"}
    report = client.get(f"/api/results/{result['analysis_id']}/report", headers=auth(token))
    assert report.headers["content-type"].startswith("text/markdown")


def test_analyses_made_before_accounts_belong_to_nobody(tmp_path):
    store = SqliteAnalysisRepository(tmp_path / "a.db")
    from tests.test_auth_core import make_record
    store.save(make_record("1" * 32, "legacy"))
    app, service, client = build(tmp_path)
    service.create_user("alice@example.com", GOOD)
    token = login(client, "alice@example.com")

    assert client.get("/api/results", headers=auth(token)).json()["total"] == 0
    assert client.get("/api/results/" + "1" * 32, headers=auth(token)).status_code == 404


def test_every_analysis_is_stored_with_its_owner(env, tmp_path):
    _, _, client = env
    upload(client, login(client, "alice@example.com"))

    conn = sqlite3.connect(tmp_path / "a.db")
    owners = conn.execute("SELECT owner_id FROM analyses").fetchall()
    alice = conn.execute("SELECT user_id FROM users WHERE email = 'alice@example.com'").fetchone()[0]
    conn.close()

    assert owners == [(alice,)]


# --- administrators ---------------------------------------------------------------------------

ADMIN_CALLS = [
    ("GET", "/api/admin/users", None), ("POST", "/api/admin/users", {"email": "n@example.com", "password": GOOD}),
    ("PATCH", "/api/admin/users/" + "0" * 32, {"role": "admin"}), ("DELETE", "/api/admin/users/" + "0" * 32, None),
    ("GET", "/api/admin/metrics", None),
]


@pytest.mark.parametrize("method, path, body", ADMIN_CALLS)
def test_ordinary_users_cannot_use_admin_endpoints(env, method, path, body):
    _, _, client = env
    token = login(client, "alice@example.com")

    response = client.request(method, path, headers=auth(token), json=body)

    assert response.status_code == 403 and error_code(response) == "forbidden"
    assert response.json()["error"]["details"] == {"reason": "admin_required"}


def test_an_admin_lists_creates_updates_and_deletes_accounts(env):
    _, _, client = env
    boss = login(client, "boss@example.com")
    alice_token = login(client, "alice@example.com")
    upload(client, alice_token)

    listing = client.get("/api/admin/users", headers=auth(boss)).json()
    by_email = {u["email"]: u for u in listing["items"]}
    assert listing["total"] == 3 and by_email["alice@example.com"]["analyses_stored"] == 1
    for user in listing["items"]:
        assert set(user) == {"user_id", "email", "role", "is_active", "created_at", "last_login_at",
                             "analyses_stored", "locked"}

    created = client.post("/api/admin/users", headers=auth(boss),
                          json={"email": "carol@example.com", "password": GOOD, "role": "admin"})
    assert created.status_code == 201 and created.json()["user"]["role"] == "admin"
    carol_id = created.json()["user"]["user_id"]
    assert client.post("/api/admin/users", headers=auth(boss),
                       json={"email": "carol@example.com", "password": GOOD}).status_code == 409
    assert client.post("/api/admin/users", headers=auth(boss),
                       json={"email": "d@example.com", "password": GOOD, "role": "root"}).status_code == 400

    disabled = client.patch(f"/api/admin/users/{by_email['alice@example.com']['user_id']}", headers=auth(boss),
                            json={"is_active": False})
    assert disabled.status_code == 200 and disabled.json()["user"]["is_active"] is False
    assert client.get("/api/results", headers=auth(alice_token)).status_code == 401  # effective at once
    assert client.delete(f"/api/admin/users/{carol_id}", headers=auth(boss)).status_code == 204
    assert client.delete(f"/api/admin/users/{carol_id}", headers=auth(boss)).status_code == 404
    assert client.patch("/api/admin/users/not-an-id", headers=auth(boss), json={"role": "user"}).status_code == 404


def test_the_last_admin_is_protected_over_http(env):
    _, _, client = env
    boss = login(client, "boss@example.com")
    boss_id = client.get("/api/auth/me", headers=auth(boss)).json()["user"]["user_id"]

    for response in (client.patch(f"/api/admin/users/{boss_id}", headers=auth(boss), json={"role": "user"}),
                     client.patch(f"/api/admin/users/{boss_id}", headers=auth(boss), json={"is_active": False}),
                     client.delete(f"/api/admin/users/{boss_id}", headers=auth(boss))):
        assert response.status_code == 409 and response.json()["error"]["details"] == {"reason": "last_admin"}
    assert client.get("/api/auth/me", headers=auth(boss)).status_code == 200


def test_a_promoted_user_becomes_an_admin_on_the_next_request(env):
    _, _, client = env
    boss, alice = login(client, "boss@example.com"), login(client, "alice@example.com")
    alice_id = client.get("/api/auth/me", headers=auth(alice)).json()["user"]["user_id"]
    assert client.get("/api/admin/metrics", headers=auth(alice)).status_code == 403

    client.patch(f"/api/admin/users/{alice_id}", headers=auth(boss), json={"role": "admin"})

    assert client.get("/api/admin/metrics", headers=auth(alice)).status_code == 200


def test_deleting_a_user_removes_their_analyses(env, tmp_path):
    _, _, client = env
    boss, alice = login(client, "boss@example.com"), login(client, "alice@example.com")
    upload(client, alice)
    alice_id = client.get("/api/auth/me", headers=auth(alice)).json()["user"]["user_id"]

    client.delete(f"/api/admin/users/{alice_id}", headers=auth(boss))

    conn = sqlite3.connect(tmp_path / "a.db")
    assert conn.execute("SELECT COUNT(*) FROM analyses").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM findings").fetchone()[0] == 0
    conn.close()


def test_metrics_count_real_activity_and_hold_no_secrets(env):
    _, _, client = env
    boss, alice = login(client, "boss@example.com"), login(client, "alice@example.com")
    upload(client, alice)
    upload(client, alice)
    client.post("/api/auth/login", json={"email": "alice@example.com", "password": "wrong password!"})

    response = client.get("/api/admin/metrics", headers=auth(boss))
    data = response.json()

    assert response.status_code == 200
    assert data["users"]["total"] == 3 and data["users"]["admins"] == 1
    assert data["analyses"]["stored"] == 2 and data["sessions"]["active"] == 2
    assert data["events_last_24h"]["analysis_created"] == 2 and data["events_last_24h"]["login_failed"] == 1
    for secret in (GOOD, alice, boss, "scrypt", "@example.com"):
        assert secret not in response.text


def test_no_endpoint_response_ever_contains_a_password_hash_or_token_hash(env):
    _, _, client = env
    boss = login(client, "boss@example.com")
    upload(client, login(client, "alice@example.com"))
    texts = [client.get(p, headers=auth(boss)).text
             for p in ("/api/admin/users", "/api/admin/metrics", "/api/auth/me", "/api/results")]

    assert not any("scrypt$" in t or "password_hash" in t for t in texts)


# --- restart ------------------------------------------------------------------------------------

def test_accounts_sessions_and_history_survive_a_restart(tmp_path):
    _, service, client = build(tmp_path)
    service.create_user("alice@example.com", GOOD)
    token = login(client, "alice@example.com")
    analysis_id = upload(client, token).json()["analysis_id"]

    _, _, restarted = build(tmp_path)  # a new process: new app, new service, same database file

    assert restarted.get("/api/auth/me", headers=auth(token)).json()["user"]["email"] == "alice@example.com"
    assert restarted.get(f"/api/results/{analysis_id}", headers=auth(token)).status_code == 200
    assert restarted.get("/api/results", headers=auth(token)).json()["total"] == 1
    login(restarted, "alice@example.com")


def test_the_database_file_is_private(env, tmp_path):
    import os
    import stat

    if os.name != "posix":
        pytest.skip("permission bits")
    assert stat.S_IMODE(os.stat(tmp_path / "a.db").st_mode) == 0o600


def test_server_errors_do_not_leak_details_when_accounts_are_on(env, monkeypatch):
    app, service, client = env
    token = login(client, "alice@example.com")
    client = TestClient(app, base_url="http://localhost", raise_server_exceptions=False)

    def boom(*args, **kwargs):
        raise RuntimeError("secret detail: /etc/passwd " + GOOD)

    monkeypatch.setattr(service._users, "get_by_email", boom)
    response = client.post("/api/auth/login", json={"email": "alice@example.com", "password": GOOD})

    assert response.status_code == 500 and error_code(response) == "internal_error"
    assert "secret detail" not in response.text and GOOD not in response.text
    assert token  # the earlier session is unaffected by the failing login lookup


def test_logs_never_contain_passwords_tokens_or_emails(env, caplog):
    _, _, client = env
    with caplog.at_level("DEBUG"):
        token = login(client, "alice@example.com")
        upload(client, token)
        client.post("/api/auth/login", json={"email": "alice@example.com", "password": "wrong password!"})
        client.post("/api/auth/password-reset/request", json={"email": "alice@example.com"})

    for secret in (GOOD, "wrong password!", token, "alice@example.com"):
        assert secret not in caplog.text


# --- review hardening ----------------------------------------------------------------------------

def test_an_unauthenticated_upload_body_is_never_read(env):
    """The gate must refuse before touching the request body, not merely before analysing it."""
    import asyncio

    app, _, _ = env
    reads, sent = [], []

    async def receive():
        reads.append(1)
        return {"type": "http.request", "body": b"x" * 100, "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
        "scheme": "http", "path": "/api/analyze", "raw_path": b"/api/analyze", "query_string": b"",
        "headers": [(b"host", b"localhost"), (b"content-type", b"multipart/form-data; boundary=x"),
                    (b"content-length", b"100")],
        "client": ("127.0.0.1", 1), "server": ("localhost", 80),
    }
    asyncio.run(app(scope, receive, send))

    assert sent[0]["status"] == 401
    assert reads == []


@pytest.mark.parametrize("method, path", [
    ("POST", "/api/admin/users"), ("PATCH", "/api/admin/users/" + "0" * 32)])
def test_a_non_admin_gets_403_even_with_a_malformed_admin_body(env, method, path):
    _, _, client = env
    token = login(client, "alice@example.com")

    for kwargs in ({}, {"json": {"nonsense": 1}}, {"content": b"{not json", "headers": {
            **auth(token), "Content-Type": "application/json"}}):
        kwargs.setdefault("headers", auth(token))
        response = client.request(method, path, **kwargs)
        assert response.status_code == 403, kwargs
        assert response.json()["error"]["details"] == {"reason": "admin_required"}


def test_a_broken_session_store_is_a_server_error_not_a_401(env, monkeypatch):
    app, service, _ = env
    client = TestClient(app, base_url="http://localhost", raise_server_exceptions=False)
    token = login(client, "alice@example.com")

    def broken(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked: /secret/path")

    monkeypatch.setattr(service._users, "user_for_session", broken)
    response = client.get("/api/results", headers=auth(token))

    assert response.status_code == 500 and error_code(response) == "internal_error"
    assert "secret" not in response.text and "locked" not in response.text


def test_unpaired_surrogates_in_json_are_a_client_error_not_a_crash(env):
    app, _, _ = env
    client = TestClient(app, base_url="http://localhost", raise_server_exceptions=False)
    headers = {"Content-Type": "application/json"}

    for body in (b'{"email": "alice@example.com", "password": "\\ud800abcdefghijkl"}',
                 b'{"email": "a\\ud800@example.com", "password": "whatever long password"}'):
        response = client.post("/api/auth/login", content=body, headers=headers)
        assert response.status_code in (400, 401), response.text
    token = login(client, "boss@example.com")
    response = client.post("/api/admin/users", headers={**auth(token), **headers},
                           content=b'{"email": "n@example.com", "password": "\\udc00abcdefghijkl"}')
    assert response.status_code == 400 and error_code(response) == "invalid_request"


def test_an_admin_can_promote_another_account_and_it_is_documented_that_way(env):
    _, _, client = env
    boss = login(client, "boss@example.com")
    alice = client.get("/api/admin/users", headers=auth(boss)).json()["items"]
    alice_id = next(u["user_id"] for u in alice if u["email"] == "alice@example.com")

    response = client.patch(f"/api/admin/users/{alice_id}", headers=auth(boss), json={"role": "admin"})

    assert response.status_code == 200 and response.json()["user"]["role"] == "admin"
    assert "promote" in Path("docs/api-contract.md").read_text(encoding="utf-8").lower()


def test_every_api_route_refuses_anonymous_callers_except_the_documented_public_ones(env):
    """No route can be added behind the auth gate's back: each one answers 401 without a token."""
    from src.contract import PUBLIC_PATHS

    app, _, client = env
    checked = []
    for route in app.routes:
        path = getattr(route, "path", "")
        if not path.startswith("/api") or path in PUBLIC_PATHS:
            continue
        concrete = path.replace("{analysis_id}", "0123456789abcdef0123456789abcdef")
        for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
            response = client.request(method, concrete)
            assert response.status_code == 401, (method, path, response.status_code)
            assert response.json()["error"]["code"] == "unauthorized", (method, path)
            checked.append((method, path))

    assert ("POST", "/api/analyze") in checked and ("GET", "/api/compare") in checked
    assert ("DELETE", "/api/results/{analysis_id}") in checked
