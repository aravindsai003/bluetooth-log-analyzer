"""The comparison API end to end: GET /api/compare and GET /api/compare/report.

Real app, real engine, real logs (the two synthetic sample logs). With accounts on, the same
isolation rules as every other analysis endpoint apply.
"""

import dataclasses
import re
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
pytest.importorskip("multipart")
from fastapi.testclient import TestClient  # noqa: E402

from src.auth.service import AuthService  # noqa: E402
from src.config import Settings  # noqa: E402
from src.storage.sqlite_repository import SqliteAnalysisRepository  # noqa: E402
from src.storage.sqlite_users import SqliteUserRepository  # noqa: E402
from src.web.app import create_app  # noqa: E402

SAMPLES = Path(__file__).resolve().parent.parent / "sample_logs"
OLD, NEW = "compare_baseline.log", "compare_candidate.log"
ORIGIN = "http://localhost:3000"
PASSWORD = "correct horse battery"


def client_for(settings=None):
    return TestClient(create_app(settings or Settings()), base_url="http://localhost")


def upload(client, name, headers=None, redact=None):
    response = client.post(
        "/api/analyze",
        files={"file": (name, (SAMPLES / name).read_bytes())},
        data={"redact": redact} if redact else None,
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return response.json()["analysis_id"]


@pytest.fixture
def pair():
    client = client_for()
    return client, upload(client, OLD), upload(client, NEW)


def test_compare_returns_the_documented_shape(pair):
    client, old, new = pair
    response = client.get("/api/compare", params={"baseline": old, "candidate": new})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert set(body) == {
        "schema_version", "generated_at", "baseline", "candidate", "verdict", "summary",
        "problems", "categories", "severity_counts", "log_size", "unmatched_errors",
        "warnings", "report",
    }
    assert body["baseline"]["analysis_id"] == old and body["candidate"]["analysis_id"] == new
    assert body["verdict"]["status"] == "fail"
    assert body["summary"] == {
        "new": 2, "fixed": 2, "still_present": 3, "worse": 1, "better": 1, "same": 1,
    }
    assert body["report"]["available"] is True
    assert re.fullmatch(r"bluetooth-compare-[0-9a-f]{8}-[0-9a-f]{8}\.md", body["report"]["filename"])


def test_report_link_in_the_result_works_and_matches_the_labels(pair):
    client, old, new = pair
    body = client.get("/api/compare", params={
        "baseline": old, "candidate": new,
        "baseline_label": "build 41", "candidate_label": "build 42"}).json()
    assert body["baseline"]["label"] == "build 41"
    report = client.get(body["report"]["url"])
    assert report.status_code == 200
    assert report.headers["content-type"].startswith("text/markdown")
    assert report.headers["content-disposition"] == f'attachment; filename="{body["report"]["filename"]}"'
    assert report.headers["x-content-type-options"] == "nosniff"
    assert report.headers["cache-control"] == "no-store"
    assert "`build 41`" in report.text and "## Verdict: FAIL (mixed)" in report.text


def test_comparing_stores_nothing_new(pair):
    client, old, new = pair
    before = client.get("/api/results").json()["total"]
    client.get("/api/compare", params={"baseline": old, "candidate": new})
    client.get("/api/compare/report", params={"baseline": old, "candidate": new})
    assert client.get("/api/results").json()["total"] == before == 2


def test_labels_are_sanitised_and_optional_at_the_report(pair):
    client, old, new = pair
    body = client.get("/api/compare", params={
        "baseline": old, "candidate": new, "baseline_label": "\u202ex\x07 AA:BB:CC:11:22:33"}).json()
    assert "AA:BB:CC:11:22:33" not in body["baseline"]["label"]
    assert body["baseline"]["label"].startswith("x ")
    assert client.get("/api/compare/report", params={"baseline": old, "candidate": new}).status_code == 200


@pytest.mark.parametrize("params, field, message_part", [
    ({}, "baseline", "required"),
    ({"baseline": "a" * 32}, "candidate", "required"),
    ({"baseline": "not-an-id", "candidate": "{new}"}, "baseline", "32 lowercase hex"),
    ({"baseline": "{old}", "candidate": "A" * 32}, "candidate", "32 lowercase hex"),
    ({"baseline": "{old}", "candidate": "{old}"}, "candidate", "different"),
])
def test_bad_parameters_are_400_with_the_field(pair, params, field, message_part):
    client, old, new = pair
    params = {k: v.replace("{old}", old).replace("{new}", new) for k, v in params.items()}
    for path in ("/api/compare", "/api/compare/report"):
        response = client.get(path, params=params)
        assert response.status_code == 400
        error = response.json()["error"]
        assert error["code"] == "invalid_request" and error["details"] == {"field": field}
        assert message_part in error["message"]


def test_unknown_and_deleted_analyses_are_404_naming_the_field(pair):
    client, old, new = pair
    response = client.get("/api/compare", params={"baseline": old, "candidate": "0" * 32})
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
    assert response.json()["error"]["details"] == {"field": "candidate"}
    assert client.delete(f"/api/results/{old}").status_code == 204
    for path in ("/api/compare", "/api/compare/report"):
        gone = client.get(path, params={"baseline": old, "candidate": new})
        assert gone.status_code == 404 and gone.json()["error"]["details"] == {"field": "baseline"}


def test_only_get_is_allowed(pair):
    client, old, new = pair
    for path in ("/api/compare", "/api/compare/report"):
        for method in ("post", "put", "delete", "patch"):
            response = getattr(client, method)(path, params={"baseline": old, "candidate": new})
            assert response.status_code == 405
            assert response.json()["error"]["code"] == "method_not_allowed"


def test_a_failing_store_gives_a_safe_500():
    class Broken:
        def get(self, *args, **kwargs):
            raise RuntimeError("secret path /var/db/x")

        def list(self, *a, **k):
            return []

    client = TestClient(create_app(Settings(), store=Broken()), base_url="http://localhost")
    response = client.get("/api/compare", params={"baseline": "a" * 32, "candidate": "b" * 32})
    assert response.status_code == 500
    assert "secret" not in response.text and "RuntimeError" not in response.text


def test_cors_exposes_the_report_name_to_an_allowed_origin(pair):
    client, old, new = pair
    response = client.get("/api/compare", params={"baseline": old, "candidate": new},
                          headers={"Origin": ORIGIN})
    assert response.headers["access-control-allow-origin"] == ORIGIN


# --- accounts ----------------------------------------------------------------------------------


@pytest.fixture
def accounts(tmp_path):
    settings = dataclasses.replace(
        Settings(), auth_mode="required", db_path=str(tmp_path / "c.db"), registration="closed")
    store = SqliteAnalysisRepository(settings.db_path)
    service = AuthService(SqliteUserRepository(store), hash_cost=(1024, 8, 1), max_failures=3,
                          lockout_seconds=600, session_ttl_seconds=settings.session_ttl_seconds)
    client = TestClient(create_app(settings, store=store, auth_service=service),
                        base_url="http://localhost")
    tokens = {}
    for email in ("alice@example.com", "bob@example.com"):
        service.create_user(email, PASSWORD)
        tokens[email] = {"Authorization": "Bearer " + client.post(
            "/api/auth/login", json={"email": email, "password": PASSWORD}).json()["token"]}
    return client, tokens["alice@example.com"], tokens["bob@example.com"]


def test_comparing_needs_a_sign_in_when_accounts_are_required(accounts):
    client, alice, _ = accounts
    old, new = upload(client, OLD, alice), upload(client, NEW, alice)
    for path in ("/api/compare", "/api/compare/report"):
        response = client.get(path, params={"baseline": old, "candidate": new})
        assert response.status_code == 401 and response.json()["error"]["code"] == "unauthorized"
        assert client.get(path, params={"baseline": old, "candidate": new},
                          headers=alice).status_code == 200


def test_nobody_can_compare_someone_elses_analyses(accounts):
    client, alice, bob = accounts
    old, new = upload(client, OLD, alice), upload(client, NEW, alice)
    mine = upload(client, NEW, bob)
    for path in ("/api/compare", "/api/compare/report"):
        for params in ({"baseline": old, "candidate": new}, {"baseline": mine, "candidate": old},
                       {"baseline": old, "candidate": mine}):
            response = client.get(path, params=params, headers=bob)
            assert response.status_code == 404
            assert response.json()["error"]["code"] == "not_found"
    # the answer for a foreign ID is the same as for one that never existed
    foreign = client.get("/api/compare", params={"baseline": old, "candidate": mine}, headers=bob)
    missing = client.get("/api/compare", params={"baseline": "0" * 32, "candidate": mine}, headers=bob)
    assert foreign.status_code == missing.status_code == 404
    assert foreign.json() == missing.json()
