"""End-to-end tests of the HTTP API (FastAPI + the real analysis engine).

These need FastAPI and httpx (``pip install -r requirements-dev.txt``). Without
them the whole module is skipped, so the engine tests still run anywhere.
Nothing here is mocked except where a test injects a deliberately failing store.
"""

import dataclasses
import json
import re
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
pytest.importorskip("multipart")

from fastapi.testclient import TestClient  # noqa: E402

from src.config import Settings  # noqa: E402
from src.detectors import DEFAULT_RULES, RuleConfigError  # noqa: E402
from src.service import analyze_upload  # noqa: E402
from src.web.app import create_app  # noqa: E402

SAMPLES = Path(__file__).resolve().parent.parent / "sample_logs"
ORIGIN = "http://localhost:3000"
MAC = "AA:BB:CC:DD:EE:FF"
ID_RE = re.compile(r"^[0-9a-f]{32}\Z")

LOG_WITH_MAC = (
    "[    1.000000] Bluetooth: hci0: command 0x0c03 tx timeout\n"
    f"[    2.000000] Bluetooth: hci0: connection to {MAC} failed\n"
    "[    3.000000] Bluetooth: hci0: Opcode 0x0c03 failed: -110\n"
).encode()


def make_client(settings=None, **kwargs):
    app = create_app(settings or Settings(), **kwargs)
    # Requests come from "localhost": the app refuses other Host headers (src/web/guard.py).
    return TestClient(app, base_url="http://localhost", raise_server_exceptions=False)


@pytest.fixture()
def client():
    return make_client()


def upload(client, data=LOG_WITH_MAC, name="bt.log", headers=None, fields=None):
    return client.post(
        "/api/analyze", files={"file": (name, data, "text/plain")}, data=fields, headers=headers
    )


def sample(name):
    return (SAMPLES / name).read_bytes()


def assert_error(response, status, code):
    assert response.status_code == status
    body = response.json()
    assert set(body) == {"error"}
    assert set(body["error"]) == {"code", "message", "details"}
    assert body["error"]["code"] == code
    assert isinstance(body["error"]["message"], str) and body["error"]["message"]
    assert isinstance(body["error"]["details"], dict)
    assert "Traceback" not in response.text


# --- health ------------------------------------------------------------------

def test_health(client):
    response = client.get("/api/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["version"] == "1.0"
    assert body["rule_count"] == len(DEFAULT_RULES)
    assert body["limits"]["max_upload_bytes"] == Settings().max_upload_bytes
    assert body["limits"]["max_result_entries"] == Settings().max_result_entries
    assert response.headers["cache-control"] == "no-store"


# --- analyze -----------------------------------------------------------------

def test_analyze_returns_201_with_location_and_the_engines_real_result(client):
    data = sample("dmesg_sample.log")

    response = upload(client, data, "dmesg_sample.log")

    assert response.status_code == 201
    body = response.json()
    assert ID_RE.match(body["analysis_id"])
    assert response.headers["location"] == "/api/results/" + body["analysis_id"]
    expected = analyze_upload(data, "dmesg_sample.log").result
    for key in ("total_entries", "severity_counts", "time_span", "sources", "top_problems", "findings"):
        assert body[key] == expected[key], key
    assert body["source"] == "dmesg_sample.log"
    assert body["report"]["available"] is True
    assert body["report"]["url"] == "/api/results/{}/report".format(body["analysis_id"])


def test_analyze_json_journal_log(client):
    response = upload(client, sample("journal_json_sample.log"), "journal.json")

    assert response.status_code == 201
    assert response.json()["total_entries"] > 0


def test_each_upload_gets_its_own_id(client):
    first = upload(client).json()["analysis_id"]
    second = upload(client).json()["analysis_id"]

    assert first != second


def test_findings_have_severity_category_and_timestamps(client):
    findings = upload(client).json()["findings"]

    assert findings
    for finding in findings:
        assert finding["severity"] in {"ERROR", "WARNING", "INFO"}
        assert finding["category"]
        assert {"first_seen", "last_seen", "count", "rule", "title", "advice"} <= set(finding)


def test_mac_addresses_never_appear_in_any_output(client):
    created = upload(client, name="aa-bb-cc-dd-ee-ff.log")
    analysis_id = created.json()["analysis_id"]

    result = client.get("/api/results/" + analysis_id)
    report = client.get("/api/results/{}/report".format(analysis_id))

    for response in (created, result, report):
        assert MAC not in response.text
        assert MAC.lower() not in response.text
    assert "<MAC>" in report.text


# --- results and report ------------------------------------------------------

def test_result_matches_what_analyze_returned(client):
    created = upload(client).json()

    response = client.get("/api/results/" + created["analysis_id"])

    assert response.status_code == 200
    assert response.json() == created
    assert response.headers["cache-control"] == "no-store"


def test_report_is_a_markdown_download(client):
    analysis_id = upload(client).json()["analysis_id"]

    response = client.get("/api/results/{}/report".format(analysis_id))

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/markdown")
    disposition = response.headers["content-disposition"]
    assert disposition.startswith("attachment; filename=")
    assert disposition.endswith('.md"')
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.text.startswith("#")
    assert "hci" in response.text.lower()


def test_report_filename_matches_the_result(client):
    created = upload(client).json()
    response = client.get(created["report"]["url"])

    assert 'filename="{}"'.format(created["report"]["filename"]) in response.headers["content-disposition"]


@pytest.mark.parametrize("path", ["/api/results/{}", "/api/results/{}/report"])
def test_unknown_id_is_404(client, path):
    assert_error(client.get(path.format("0" * 32)), 404, "not_found")


@pytest.mark.parametrize(
    "bad_id", ["abc", "../../etc/passwd", "A" * 32, "0" * 31, "0" * 33, "g" * 32, "%00", "0" * 32 + "%0A"]
)
@pytest.mark.parametrize("suffix", ["", "/report"])
def test_malformed_ids_are_404_not_500(client, bad_id, suffix):
    assert_error(client.get("/api/results/" + bad_id + suffix), 404, "not_found")


# --- upload errors -----------------------------------------------------------

def test_empty_file(client):
    assert_error(upload(client, b""), 400, "empty_file")


def test_whitespace_only_file(client):
    assert_error(upload(client, b"  \n\n\t\n"), 400, "empty_file")


def test_binary_file(client):
    assert_error(upload(client, b"\x00\x01\x02\x03" * 100), 415, "unsupported_file_content")


def test_missing_file_field(client):
    response = client.post("/api/analyze", files={"other": ("x.log", b"hello", "text/plain")})

    assert_error(response, 400, "missing_file")


def test_no_body_at_all(client):
    assert_error(client.post("/api/analyze"), 400, "missing_file")


def test_json_body_is_rejected(client):
    response = client.post("/api/analyze", json={"file": "not a file"})

    assert response.status_code == 400
    assert response.json()["error"]["code"] in {"missing_file", "invalid_request"}


def test_broken_multipart_is_a_400_not_a_500(client):
    response = client.post(
        "/api/analyze",
        content=b"--XX\r\nthis is not valid multipart",
        headers={"content-type": "multipart/form-data; boundary=XX"},
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] in {"missing_file", "invalid_request"}


def test_file_over_the_limit_is_rejected_by_the_service():
    small = make_client(dataclasses.replace(Settings(), max_upload_bytes=1000))

    response = upload(small, b"x" * 2000)

    assert_error(response, 413, "file_too_large")
    assert response.json()["error"]["details"] == {"max_bytes": 1000, "received_bytes": 2000}


def test_file_far_over_the_limit_is_cut_off_before_it_is_read():
    small = make_client(dataclasses.replace(Settings(), max_upload_bytes=1000))

    response = upload(small, b"x" * 300_000)

    assert_error(response, 413, "file_too_large")
    assert response.json()["error"]["details"]["max_bytes"] == 1000
    assert response.json()["error"]["details"]["received_bytes"] is None


def test_file_exactly_at_the_limit_is_accepted():
    line = b"[    1.000000] Bluetooth: hci0: command 0x0c03 tx timeout\n"
    data = (line * 40)[:1000]
    small = make_client(dataclasses.replace(Settings(), max_upload_bytes=1000))

    assert upload(small, data).status_code == 201


# --- routing -----------------------------------------------------------------

def test_unknown_route(client):
    assert_error(client.get("/api/nothing"), 404, "not_found")


def test_trailing_slash_is_not_redirected(client):
    response = client.get("/api/health/", follow_redirects=False)

    assert_error(response, 404, "not_found")


def test_wrong_method_is_405_with_allow_header(client):
    response = client.get("/api/analyze")

    assert_error(response, 405, "method_not_allowed")
    assert "POST" in response.headers["allow"]


def test_openapi_lists_the_contract_endpoints(client):
    paths = client.get("/openapi.json").json()["paths"]

    assert set(paths) == {
        "/api/health", "/api/analyze", "/api/results", "/api/results/{analysis_id}",
        "/api/results/{analysis_id}/report",
        "/api/compare", "/api/compare/report",
        "/api/auth/config",  # always there; it says whether accounts are on
    }
    assert set(paths["/api/results"]) == {"get"}
    assert set(paths["/api/results/{analysis_id}"]) == {"get", "delete"}


# --- CORS --------------------------------------------------------------------

def test_cors_preflight_for_the_upload(client):
    response = client.options(
        "/api/analyze",
        headers={
            "Origin": ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        },
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == ORIGIN
    assert "POST" in response.headers["access-control-allow-methods"]
    assert "access-control-allow-credentials" not in response.headers


def test_cors_headers_and_exposed_headers_on_a_real_response(client):
    response = upload(client, headers={"Origin": ORIGIN})

    assert response.headers["access-control-allow-origin"] == ORIGIN
    exposed = response.headers["access-control-expose-headers"].lower()
    assert "location" in exposed and "content-disposition" in exposed


def test_unlisted_origin_gets_no_cors_headers(client):
    response = client.get("/api/health", headers={"Origin": "http://evil.example"})

    assert "access-control-allow-origin" not in response.headers


def test_413_and_404_also_carry_cors_headers():
    small = make_client(dataclasses.replace(Settings(), max_upload_bytes=1000))

    too_big = upload(small, b"x" * 300_000, headers={"Origin": ORIGIN})
    missing = small.get("/api/results/" + "0" * 32, headers={"Origin": ORIGIN})

    assert too_big.status_code == 413 and missing.status_code == 404
    assert too_big.headers["access-control-allow-origin"] == ORIGIN
    assert missing.headers["access-control-allow-origin"] == ORIGIN


def test_custom_cors_origin_from_settings():
    custom = make_client(dataclasses.replace(Settings(), cors_origins=("https://app.example",)))

    allowed = custom.get("/api/health", headers={"Origin": "https://app.example"})
    refused = custom.get("/api/health", headers={"Origin": ORIGIN})

    assert allowed.headers["access-control-allow-origin"] == "https://app.example"
    assert "access-control-allow-origin" not in refused.headers


# --- failures and configuration ----------------------------------------------

class BrokenStore:
    def save(self, record):
        raise RuntimeError("disk on fire: secret-internal-detail")

    def get(self, analysis_id):
        raise RuntimeError("disk on fire: secret-internal-detail")

    def list(self, limit, offset):
        raise RuntimeError("disk on fire: secret-internal-detail")

    def delete(self, analysis_id):
        raise RuntimeError("disk on fire: secret-internal-detail")


def test_store_failure_is_a_500_that_leaks_nothing():
    broken = make_client(store=BrokenStore())

    for response in (upload(broken), broken.get("/api/results/" + "0" * 32),
                     broken.get("/api/results/{}/report".format("0" * 32)),
                     broken.get("/api/results"), broken.delete("/api/results/" + "0" * 32)):
        assert_error(response, 500, "internal_error")
        assert "secret-internal-detail" not in response.text


def test_500_still_carries_cors_headers():
    broken = make_client(store=BrokenStore())

    assert upload(broken, headers={"Origin": ORIGIN}).headers["access-control-allow-origin"] == ORIGIN


def test_custom_rules_file_changes_what_is_detected(tmp_path):
    rules_file = tmp_path / "rules.json"
    rules_file.write_text(json.dumps([{
        "name": "my_rule", "title": "My rule", "pattern": "banana",
        "advice": "Peel it.", "category": "custom", "severity": "WARNING",
    }]))
    custom = make_client(dataclasses.replace(Settings(), rules_file=str(rules_file)))

    assert custom.get("/api/health").json()["rule_count"] == 1
    findings = upload(custom, b"[ 1.0] Bluetooth: hci0: banana split\n").json()["findings"]

    assert [f["rule"] for f in findings] == ["my_rule"]
    assert findings[0]["category"] == "custom" and findings[0]["severity"] == "WARNING"


def test_invalid_rules_file_stops_startup(tmp_path):
    rules_file = tmp_path / "rules.json"
    rules_file.write_text("{ not json")

    with pytest.raises(RuleConfigError):
        create_app(dataclasses.replace(Settings(), rules_file=str(rules_file)))


def test_two_apps_do_not_share_results():
    first, second = make_client(), make_client()
    analysis_id = upload(first).json()["analysis_id"]

    assert first.get("/api/results/" + analysis_id).status_code == 200
    assert second.get("/api/results/" + analysis_id).status_code == 404


def test_results_expire(client):
    clock = {"now": 1000.0}
    from src.store import InMemoryResultStore

    store = InMemoryResultStore(max_items=10, ttl_seconds=60, clock=lambda: clock["now"])
    expiring = make_client(store=store)
    analysis_id = upload(expiring).json()["analysis_id"]
    clock["now"] += 61

    assert_error(expiring.get("/api/results/" + analysis_id), 404, "not_found")


# --- the fields the frontend reads --------------------------------------------

def test_the_result_has_the_flat_shape_the_frontend_requires(client):
    body = upload(client).json()

    assert isinstance(body["total_entries"], int)
    assert set(body["severity_counts"]) == {"ERROR", "WARNING", "INFO"}
    assert isinstance(body["findings"], list)
    assert isinstance(body["source"], str)
    assert body["generated_at"].endswith("Z")
    assert body["redacted"] is True


def test_entries_come_back_with_severity_and_rules(client):
    body = upload(client).json()

    assert body["entries_total"] == body["total_entries"] == len(body["entries"]) == 3
    assert body["entries_truncated"] is False
    per_severity = {s: sum(e["severity"] == s for e in body["entries"]) for s in ("ERROR", "WARNING", "INFO")}
    assert per_severity == body["severity_counts"]
    assert any(e["rules"] for e in body["entries"])
    assert MAC not in json.dumps(body)


def test_entries_are_capped_by_the_setting():
    small = make_client(dataclasses.replace(Settings(), max_result_entries=2))

    body = upload(small).json()

    assert len(body["entries"]) == 2
    assert body["entries_total"] == 3 and body["entries_truncated"] is True
    assert body["total_entries"] == 3  # statistics are never capped


# --- the optional redact field -------------------------------------------------

def test_redact_false_returns_real_addresses_in_result_and_report(client):
    created = upload(client, fields={"redact": "false"})
    body = created.json()

    assert created.status_code == 201
    assert body["redacted"] is False
    assert MAC in json.dumps(body)
    assert MAC in client.get("/api/results/" + body["analysis_id"]).text
    assert MAC in client.get(body["report"]["url"]).text


def test_an_empty_redact_field_counts_as_absent_and_masks(client):
    body = upload(client, fields={"redact": ""}).json()

    assert body["redacted"] is True
    assert MAC not in json.dumps(body)


@pytest.mark.parametrize("value", ["true", "TRUE"])
def test_redact_true_masks(client, value):
    body = upload(client, fields={"redact": value}).json()

    assert body["redacted"] is True
    assert MAC not in json.dumps(body)


def test_the_file_name_is_masked_even_with_redact_false(client):
    body = upload(client, name="capture-" + MAC + ".log", fields={"redact": "false"}).json()

    assert MAC not in body["source"]


@pytest.mark.parametrize("value", ["yes", "0", "maybe"])
def test_invalid_redact_is_a_400_naming_the_field(client, value):
    response = upload(client, fields={"redact": value})

    assert_error(response, 400, "invalid_request")
    assert response.json()["error"]["details"] == {"field": "redact"}


def test_an_unknown_extra_field_is_ignored(client):
    assert upload(client, fields={"something_else": "x"}).status_code == 201


def test_cors_allows_the_frontends_dev_server_by_default(client):
    response = client.options(
        "/api/analyze",
        headers={
            "Origin": "http://localhost:8080",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        },
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:8080"


# --- saved results (BTLA_STORE_DIR) ------------------------------------------

def test_results_survive_an_app_restart(tmp_path):
    settings = Settings(store_dir=str(tmp_path / "results"))
    first = make_client(settings)
    analysis_id = upload(first).json()["analysis_id"]

    second = make_client(settings)  # a new app and a new store over the same folder

    result = second.get(f"/api/results/{analysis_id}")
    assert result.status_code == 200
    assert result.json()["analysis_id"] == analysis_id
    report = second.get(f"/api/results/{analysis_id}/report")
    assert report.status_code == 200
    assert report.text.startswith("#")


def test_saved_results_are_masked_on_disk(tmp_path):
    folder = tmp_path / "results"
    client = make_client(Settings(store_dir=str(folder)))

    assert upload(client).status_code == 201

    on_disk = "".join(path.read_text(encoding="utf-8") for path in folder.glob("*.json"))
    assert on_disk
    assert MAC not in on_disk
    assert "<MAC>" in on_disk


def test_the_default_store_keeps_nothing_on_disk(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    client = make_client()

    assert upload(client).status_code == 201

    assert list(tmp_path.iterdir()) == []


def test_an_unusable_results_folder_stops_the_app_from_starting(tmp_path):
    blocker = tmp_path / "results"
    blocker.write_text("i am a file")

    from src.config import ConfigError

    with pytest.raises(ConfigError, match="BTLA_STORE_DIR"):
        create_app(Settings(store_dir=str(blocker)))


# --- serving the web app beside the API (create_app(web_dir=...)) ------------

@pytest.fixture()
def site(tmp_path):
    folder = tmp_path / "site"
    folder.mkdir()
    (folder / "index.html").write_text("<!doctype html><title>the site</title>", encoding="utf-8")
    (folder / "app.js").write_text("export const answer = 42;\n", encoding="utf-8")
    (folder / "style.css").write_text("body { margin: 0 }\n", encoding="utf-8")
    return folder


def test_the_site_is_served_at_the_root(site):
    client = make_client(web_dir=site)

    home = client.get("/")

    assert home.status_code == 200
    assert "<title>the site</title>" in home.text
    assert home.headers["content-type"].startswith("text/html")
    assert client.get("/index.html").status_code == 200


def test_site_files_get_sensible_content_types(site):
    client = make_client(web_dir=site)

    assert "javascript" in client.get("/app.js").headers["content-type"]
    assert client.get("/style.css").headers["content-type"].startswith("text/css")


def test_the_api_works_beside_the_site(site):
    client = make_client(web_dir=site)

    assert client.get("/api/health").json()["status"] == "ok"
    created = upload(client)
    assert created.status_code == 201
    analysis_id = created.json()["analysis_id"]
    assert client.get(f"/api/results/{analysis_id}").status_code == 200
    assert client.get(f"/api/results/{analysis_id}/report").status_code == 200


def test_api_errors_are_unchanged_by_the_site(site):
    client = make_client(web_dir=site)

    assert_error(client.get("/api/nothing"), 404, "not_found")
    assert_error(client.get("/api"), 404, "not_found")
    wrong_method = client.get("/api/analyze")
    assert_error(wrong_method, 405, "method_not_allowed")
    assert "POST" in wrong_method.headers["allow"]
    assert_error(client.post("/api/health"), 405, "method_not_allowed")
    assert_error(client.get("/api/health/"), 404, "not_found")


def test_a_file_named_like_an_api_path_cannot_shadow_it(site):
    (site / "api").mkdir()
    (site / "api" / "health").write_text("not the API", encoding="utf-8")

    response = make_client(web_dir=site).get("/api/health")

    assert response.json()["status"] == "ok"


def test_missing_site_files_get_the_json_error(site):
    assert_error(make_client(web_dir=site).get("/missing.html"), 404, "not_found")


def test_the_site_is_read_only(site):
    response = make_client(web_dir=site).post("/", data={"a": "b"})

    assert_error(response, 405, "method_not_allowed")


def test_the_site_cannot_read_outside_its_folder(site, tmp_path):
    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")
    client = make_client(web_dir=site)

    for path in ("/../secret.txt", "/%2e%2e/secret.txt", "/..%2fsecret.txt"):
        response = client.get(path)
        assert "secret" not in response.text, path


def test_without_a_site_the_root_is_still_a_json_404():
    assert_error(make_client().get("/"), 404, "not_found")


@pytest.mark.parametrize("bad", ["missing-folder", "empty"])
def test_web_dir_must_hold_an_index(tmp_path, bad):
    folder = tmp_path / bad
    if bad == "empty":
        folder.mkdir()

    with pytest.raises(ValueError, match="index.html"):
        create_app(Settings(), web_dir=folder)


def test_the_real_web_app_is_served_with_its_scripts():
    from src.web.__main__ import default_web_dir

    client = make_client(web_dir=default_web_dir())

    assert client.get("/").status_code == 200
    config_js = client.get("/js/config.js")
    assert config_js.status_code == 200
    assert "javascript" in config_js.headers["content-type"]


# --- history: list and delete ---------------------------------------------------

ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")
LIST_FIELDS = [
    "analysis_id", "source", "generated_at", "expires_at", "redacted", "total_entries",
    "severity_counts", "finding_count", "report",
]


def test_the_empty_history(client):
    response = client.get("/api/results")

    assert response.status_code == 200
    assert response.json() == {"items": [], "total": 0, "limit": 50, "offset": 0}


def test_list_has_the_documented_shape(client):
    created = upload(client).json()

    response = client.get("/api/results")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert list(body) == ["items", "total", "limit", "offset"]
    assert (body["total"], body["limit"], body["offset"]) == (1, 50, 0)
    (item,) = body["items"]
    assert list(item) == LIST_FIELDS
    assert item["analysis_id"] == created["analysis_id"]
    assert item["source"] == created["source"]
    assert item["generated_at"] == created["generated_at"]
    assert ISO_RE.match(item["expires_at"]) and item["expires_at"] > item["generated_at"]
    assert item["redacted"] is True
    assert item["total_entries"] == created["total_entries"]
    assert item["severity_counts"] == created["severity_counts"]
    assert item["finding_count"] == created["finding_count"]
    assert item["report"] == {
        "available": True,
        "filename": created["report"]["filename"],
        "url": created["report"]["url"],
    }


def test_list_marks_uploads_that_kept_mac_addresses(client):
    upload(client, fields={"redact": "false"})

    (item,) = client.get("/api/results").json()["items"]

    assert item["redacted"] is False


def test_list_is_newest_first_and_paginates(client):
    ids = [upload(client).json()["analysis_id"] for _ in range(3)]
    newest_first = ids[::-1]

    first = client.get("/api/results", params={"limit": 2}).json()
    rest = client.get("/api/results", params={"limit": 2, "offset": 2}).json()

    assert [i["analysis_id"] for i in first["items"]] == newest_first[:2]
    assert [i["analysis_id"] for i in rest["items"]] == newest_first[2:]
    assert first["total"] == rest["total"] == 3
    assert (first["limit"], first["offset"], rest["limit"], rest["offset"]) == (2, 0, 2, 2)
    beyond = client.get("/api/results", params={"offset": 99}).json()
    assert beyond["items"] == [] and beyond["total"] == 3


def test_the_largest_page_is_allowed(client):
    assert client.get("/api/results", params={"limit": 200}).status_code == 200


@pytest.mark.parametrize("bad", ["0", "201", "-1", "1.5", "abc", "", "1e2", "+5"])
def test_a_bad_limit_is_400_with_the_field_named(client, bad):
    response = client.get("/api/results", params={"limit": bad})

    assert_error(response, 400, "invalid_request")
    assert response.json()["error"]["details"] == {"field": "limit"}


@pytest.mark.parametrize("bad", ["-1", "1.5", "abc", "", "+5"])
def test_a_bad_offset_is_400_with_the_field_named(client, bad):
    response = client.get("/api/results", params={"offset": bad})

    assert_error(response, 400, "invalid_request")
    assert response.json()["error"]["details"] == {"field": "offset"}


def test_the_list_endpoint_only_allows_get(client):
    for response in (client.post("/api/results"), client.delete("/api/results"), client.put("/api/results")):
        assert_error(response, 405, "method_not_allowed")
        assert "GET" in response.headers["allow"]


def test_delete_removes_the_result_and_its_report(client):
    keep = upload(client).json()["analysis_id"]
    drop = upload(client).json()["analysis_id"]

    response = client.delete(f"/api/results/{drop}")

    assert response.status_code == 204
    assert response.content == b""
    assert response.headers["cache-control"] == "no-store"
    assert_error(client.get(f"/api/results/{drop}"), 404, "not_found")
    assert_error(client.get(f"/api/results/{drop}/report"), 404, "not_found")
    assert client.get(f"/api/results/{keep}").status_code == 200
    assert [i["analysis_id"] for i in client.get("/api/results").json()["items"]] == [keep]


def test_deleting_twice_is_404_the_second_time(client):
    analysis_id = upload(client).json()["analysis_id"]

    assert client.delete(f"/api/results/{analysis_id}").status_code == 204

    assert_error(client.delete(f"/api/results/{analysis_id}"), 404, "not_found")


@pytest.mark.parametrize("bad_id", ["0" * 32, "short", "A" * 32, "0" * 33, "not-an-id", "%20"])
def test_deleting_the_unknown_or_malformed_is_404(client, bad_id):
    assert_error(client.delete("/api/results/" + bad_id), 404, "not_found")


def test_the_report_url_only_allows_get(client):
    analysis_id = upload(client).json()["analysis_id"]

    response = client.delete(f"/api/results/{analysis_id}/report")

    assert_error(response, 405, "method_not_allowed")
    assert client.get(f"/api/results/{analysis_id}").status_code == 200  # nothing was deleted


def test_cors_preflight_allows_delete():
    client = make_client()

    response = client.options(
        "/api/results/" + "0" * 32,
        headers={"Origin": ORIGIN, "Access-Control-Request-Method": "DELETE"},
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == ORIGIN
    assert "DELETE" in response.headers["access-control-allow-methods"]


def test_delete_and_list_responses_carry_cors_headers(client):
    analysis_id = upload(client).json()["analysis_id"]

    listed = client.get("/api/results", headers={"Origin": ORIGIN})
    deleted = client.delete(f"/api/results/{analysis_id}", headers={"Origin": ORIGIN})

    assert listed.headers["access-control-allow-origin"] == ORIGIN
    assert deleted.status_code == 204
    assert deleted.headers["access-control-allow-origin"] == ORIGIN


# --- history with a database (BTLA_DB_PATH) ---------------------------------------

def test_a_database_changes_nothing_in_the_existing_responses(tmp_path):
    memory = make_client()
    database = make_client(Settings(db_path=str(tmp_path / "analyses.db")))

    in_memory = upload(memory).json()
    saved = upload(database).json()

    assert list(saved) == list(in_memory)
    assert list(saved["report"]) == list(in_memory["report"])
    assert database.get(f"/api/results/{saved['analysis_id']}").json() == saved
    report = database.get(f"/api/results/{saved['analysis_id']}/report")
    assert report.status_code == 200
    assert report.headers["content-disposition"] == f'attachment; filename="{saved["report"]["filename"]}"'


def test_history_and_reports_survive_an_app_restart(tmp_path):
    settings = Settings(db_path=str(tmp_path / "data" / "analyses.db"))
    first = make_client(settings)
    ids = [upload(first).json()["analysis_id"] for _ in range(2)]
    created = first.get(f"/api/results/{ids[0]}").json()
    report = first.get(f"/api/results/{ids[0]}/report").text

    second = make_client(settings)  # a new app and a new repository over the same file

    assert second.get(f"/api/results/{ids[0]}").json() == created
    assert second.get(f"/api/results/{ids[0]}/report").text == report
    listed = second.get("/api/results").json()
    assert [i["analysis_id"] for i in listed["items"]] == ids[::-1]
    assert listed["total"] == 2


def test_a_deletion_survives_an_app_restart(tmp_path):
    settings = Settings(db_path=str(tmp_path / "analyses.db"))
    first = make_client(settings)
    keep, drop = (upload(first).json()["analysis_id"] for _ in range(2))
    assert first.delete(f"/api/results/{drop}").status_code == 204

    second = make_client(settings)

    assert_error(second.get(f"/api/results/{drop}"), 404, "not_found")
    assert [i["analysis_id"] for i in second.get("/api/results").json()["items"]] == [keep]


def test_the_database_holds_no_copy_of_the_upload(tmp_path):
    marker = "UNIQUE-MARKER-NEVER-KEPT"
    settings = Settings(db_path=str(tmp_path / "analyses.db"), max_result_entries=1)
    client = make_client(settings)
    log = (
        "[    1.000000] Bluetooth: hci0: command 0x0c03 tx timeout\n"
        "[    2.000000] Bluetooth: hci0: Opcode 0x0c03 failed: -110\n"
        f"[    3.000000] Bluetooth: hci0: {marker}\n"
    ).encode()

    created = upload(client, data=log).json()

    assert created["entries_truncated"] is True
    stored = b"".join(p.read_bytes() for p in tmp_path.glob("analyses.db*"))
    assert marker.encode() not in stored


def test_database_retention_applies_to_get_list_and_delete(tmp_path):
    from src.storage.sqlite_repository import SqliteAnalysisRepository

    now = {"t": 1_800_000_000.0}
    repository = SqliteAnalysisRepository(tmp_path / "analyses.db", ttl_seconds=60, clock=lambda: now["t"])
    client = make_client(store=repository)
    analysis_id = upload(client).json()["analysis_id"]
    assert client.get("/api/results").json()["total"] == 1

    now["t"] += 60

    assert_error(client.get(f"/api/results/{analysis_id}"), 404, "not_found")
    assert_error(client.delete(f"/api/results/{analysis_id}"), 404, "not_found")
    assert client.get("/api/results").json() == {"items": [], "total": 0, "limit": 50, "offset": 0}


def test_the_maximum_count_applies_through_the_api(tmp_path):
    client = make_client(Settings(db_path=str(tmp_path / "analyses.db"), store_max_items=2))

    ids = [upload(client).json()["analysis_id"] for _ in range(3)]

    listed = client.get("/api/results").json()
    assert [i["analysis_id"] for i in listed["items"]] == ids[::-1][:2]
    assert_error(client.get(f"/api/results/{ids[0]}"), 404, "not_found")


def test_an_unusable_database_stops_the_app_from_starting(tmp_path):
    from src.config import ConfigError

    broken = tmp_path / "broken.db"
    broken.write_bytes(b"definitely not a database " * 30)

    with pytest.raises(ConfigError, match="BTLA_DB_PATH"):
        create_app(Settings(db_path=str(broken)))


def test_history_also_works_with_the_file_store(tmp_path):
    client = make_client(Settings(store_dir=str(tmp_path / "results")))
    keep, drop = (upload(client).json()["analysis_id"] for _ in range(2))

    listed = client.get("/api/results").json()
    assert [i["analysis_id"] for i in listed["items"]] == [drop, keep]
    assert client.delete(f"/api/results/{drop}").status_code == 204
    assert [i["analysis_id"] for i in client.get("/api/results").json()["items"]] == [keep]


def test_the_history_endpoints_work_beside_the_site(tmp_path):
    folder = tmp_path / "site"
    folder.mkdir()
    (folder / "index.html").write_text("<!doctype html><title>x</title>", encoding="utf-8")
    client = make_client(web_dir=folder)
    analysis_id = upload(client).json()["analysis_id"]

    assert client.get("/api/results").json()["total"] == 1
    assert client.delete(f"/api/results/{analysis_id}").status_code == 204
    assert_error(client.get("/api/results/" + analysis_id), 404, "not_found")
    assert_error(client.post("/api/results"), 405, "method_not_allowed")


# --- Phase 3: security and privacy (HTTP level) -------------------------------------------
# The same rules are tested without HTTP in tests/test_security.py.

import logging  # noqa: E402
import tempfile  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402

from src.storage.base import StorageError  # noqa: E402
from src.storage.sqlite_repository import SqliteAnalysisRepository  # noqa: E402

EVIL = "http://evil.example"
SECURITY_HEADERS = {
    "x-frame-options": "DENY",
    "content-security-policy": "frame-ancestors 'none'",
    "referrer-policy": "no-referrer",
}


def evil_client(app_client):
    """A client for the same app that reaches it under a name that is not allowed."""
    return TestClient(app_client.app, base_url="http://evil.example", raise_server_exceptions=False)


def assert_forbidden(response, reason):
    assert_error(response, 403, "forbidden")
    assert response.json()["error"]["details"] == {"reason": reason}
    assert "evil.example" not in response.text  # nothing the client sent is echoed back


def test_dns_rebinding_host_is_refused_everywhere_and_changes_nothing():
    good = make_client()
    analysis_id = upload(good).json()["analysis_id"]
    evil = evil_client(good)

    assert_forbidden(evil.get("/api/health"), "host")
    assert_forbidden(evil.get("/api/results"), "host")
    assert_forbidden(evil.get(f"/api/results/{analysis_id}"), "host")
    assert_forbidden(evil.get(f"/api/results/{analysis_id}/report"), "host")
    assert_forbidden(upload(evil), "host")
    assert_forbidden(evil.delete(f"/api/results/{analysis_id}"), "host")
    assert_forbidden(evil.options("/api/results"), "host")
    assert_forbidden(evil.get("/docs"), "host")
    assert good.get("/api/results").json()["total"] == 1  # still there, still the only one


def test_allowed_hosts_setting_is_honoured_over_http():
    settings = dataclasses.replace(Settings(), allowed_hosts=("api.lan",))
    app = create_app(settings)

    named = TestClient(app, base_url="http://api.lan:9000", raise_server_exceptions=False)
    local = TestClient(app, base_url="http://localhost", raise_server_exceptions=False)
    assert named.get("/api/health").status_code == 200
    assert_forbidden(local.get("/api/health"), "host")

    anywhere = create_app(dataclasses.replace(Settings(), allowed_hosts=("*",)))
    odd = TestClient(anywhere, base_url="http://10.1.2.3:8000", raise_server_exceptions=False)
    assert odd.get("/api/health").status_code == 200


def test_cross_site_writes_are_refused_and_change_nothing():
    client = make_client()
    analysis_id = upload(client).json()["analysis_id"]

    assert_forbidden(upload(client, headers={"Origin": EVIL}), "origin")
    assert_forbidden(client.delete(f"/api/results/{analysis_id}", headers={"Origin": EVIL}), "origin")
    assert_forbidden(upload(client, headers={"Origin": "null"}), "origin")

    assert client.get("/api/results").json()["total"] == 1
    assert client.get(f"/api/results/{analysis_id}").status_code == 200


def test_listed_and_same_origin_writes_still_work():
    client = make_client()

    assert upload(client, headers={"Origin": ORIGIN}).status_code == 201
    assert upload(client, headers={"Origin": "http://localhost"}).status_code == 201  # same origin
    analysis_id = upload(client).json()["analysis_id"]  # no Origin: curl, scripts
    assert client.delete(f"/api/results/{analysis_id}", headers={"Origin": ORIGIN}).status_code == 204


def test_preflight_from_an_unlisted_origin_is_not_granted():
    response = make_client().options(
        "/api/results/" + "0" * 32,
        headers={"Origin": EVIL, "Access-Control-Request-Method": "DELETE"},
    )

    assert "access-control-allow-origin" not in response.headers
    assert "access-control-allow-methods" not in response.headers or response.status_code >= 400


def test_every_response_forbids_framing(tmp_path):
    site_dir = tmp_path / "site"
    site_dir.mkdir()
    (site_dir / "index.html").write_text("<title>x</title>", encoding="utf-8")
    client = make_client(web_dir=site_dir)
    analysis_id = upload(client).json()["analysis_id"]

    responses = [
        client.get("/"), client.get("/api/health"), client.get("/api/results"),
        client.get(f"/api/results/{analysis_id}"), client.get(f"/api/results/{analysis_id}/report"),
        client.get("/api/results/" + "0" * 32), client.get("/api/nope"),
        upload(client), upload(client, b""), evil_client(client).get("/api/health"),
    ]
    for response in responses:
        for name, value in SECURITY_HEADERS.items():
            assert response.headers.get(name) == value, (response.url, name)


def test_the_site_is_not_served_to_a_rebinding_host(tmp_path):
    site_dir = tmp_path / "site"
    site_dir.mkdir()
    (site_dir / "index.html").write_text("<title>x</title>", encoding="utf-8")
    client = make_client(web_dir=site_dir)

    assert client.get("/").status_code == 200
    assert_forbidden(evil_client(client).get("/"), "host")


def test_wildcard_cors_cannot_be_set_by_accident():
    from src.config import ConfigError

    with pytest.raises(ConfigError):
        Settings.from_env({"BTLA_CORS_ORIGINS": "*"})


def test_a_flood_of_tiny_lines_is_a_413_with_the_line_limit():
    client = make_client()
    started = time.monotonic()

    response = upload(client, b"a\n" * (2 * 1024 * 1024))  # 4 MiB, 2 million lines

    assert_error(response, 413, "file_too_large")
    assert response.json()["error"]["details"] == {"max_lines": Settings().max_lines}
    assert time.monotonic() - started < 5  # it was ~13 s of CPU before the limit
    assert client.get("/api/results").json()["total"] == 0


def test_redact_false_warns_over_http_and_the_stored_copy_keeps_the_warning():
    client = make_client()

    created = upload(client, fields={"redact": "false"}).json()
    warnings = [w for w in created["warnings"] if w["code"] == "unredacted"]
    stored = client.get(f"/api/results/{created['analysis_id']}").json()

    assert len(warnings) == 1
    assert stored["warnings"] == created["warnings"]
    assert not [w for w in upload(client).json()["warnings"] if w["code"] == "unredacted"]


def test_bluez_style_addresses_and_hostile_file_names_are_cleaned_over_http():
    log = b"<3>[    1.0] bluetoothd: /org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF/sep1 failed\n"
    client = make_client()

    response = upload(client, log, name="../../etc/dev_AA_BB_CC_DD_EE_FF‮.log")
    analysis_id = response.json()["analysis_id"]
    everything = (
        response.text
        + client.get(f"/api/results/{analysis_id}").text
        + client.get(f"/api/results/{analysis_id}/report").text
        + client.get("/api/results").text
    )

    assert response.status_code == 201
    assert "AA_BB_CC_DD_EE_FF" not in everything
    assert response.json()["source"] == "dev_<MAC>.log"
    assert "‮" not in everything and "etc" not in response.json()["source"]


# -- the raw upload never reaches the disk -------------------------------------------------

def _big_log(target_bytes):
    line = b"[    1.000000] Bluetooth: hci0: command 0x0c03 tx timeout\n"
    return line * (target_bytes // len(line))


@pytest.fixture()
def spill_recorder(monkeypatch, tmp_path):
    """Count how often an in-memory upload buffer is moved to a temporary file."""
    calls = []
    original = tempfile.SpooledTemporaryFile.rollover

    def recording(self):
        calls.append(1)
        return original(self)

    monkeypatch.setattr(tempfile.SpooledTemporaryFile, "rollover", recording)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    return calls


def test_a_3_mib_upload_is_never_written_to_a_temporary_file(spill_recorder, tmp_path):
    client = make_client()  # create_app raises the spill threshold above the upload limit
    data = _big_log(3 * 1024 * 1024)

    response = upload(client, data)

    assert response.status_code == 201
    assert spill_recorder == []
    assert list(tmp_path.iterdir()) == []


def test_control_the_same_upload_does_spill_when_the_threshold_is_the_framework_default(
    spill_recorder, monkeypatch, tmp_path
):
    """Proves the test above can fail: with Starlette's 1 MiB default the upload is spooled."""
    from starlette.datastructures import UploadFile as StarletteUploadFile
    from starlette.formparsers import MultiPartParser

    client = make_client()
    for owner in (MultiPartParser, StarletteUploadFile):
        if hasattr(owner, "spool_max_size"):
            monkeypatch.setattr(owner, "spool_max_size", 1024 * 1024)

    response = upload(client, _big_log(3 * 1024 * 1024))

    assert response.status_code == 201
    assert spill_recorder, "the framework did not spool: the check above proves nothing"
    assert list(tmp_path.iterdir()) == []  # and it cleans up after itself


# -- errors and logs reveal nothing ------------------------------------------------------------

SECRET = "AA:BB:CC:DD:EE:FF hci0 Alice's AirPods /home/alice/private.db SELECT * FROM analyses"


class LeakyRepository(SqliteAnalysisRepository):
    def save(self, record):
        raise StorageError(f"could not save: {SECRET}")


def test_errors_and_logs_never_contain_internal_text_or_upload_content(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    client = make_client(store=LeakyRepository(tmp_path / "leaky.db"))
    log = b"<3>[    1.0] hci0: Alice's AirPods at AA:BB:CC:DD:EE:FF failed\n"

    failed = upload(client, log, name="alice-airpods.log")
    listed = client.get("/api/results")

    assert_error(failed, 500, "internal_error")
    for response in (failed, listed):
        for fragment in ("Alice", "AirPods", "/home", "SELECT", "leaky.db", str(tmp_path)):
            assert fragment not in response.text
    assert "Analysis failed" in caplog.text and "StorageError" in caplog.text
    for fragment in ("AA:BB", "Alice", "AirPods", "/home", "SELECT", "alice-airpods"):
        assert fragment not in caplog.text


def test_an_unexpected_error_in_the_analysis_is_logged_without_its_message(monkeypatch, caplog):
    import src.web.app as app_module

    def explode(*args, **kwargs):
        raise ValueError(f"bad line: {SECRET}")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(app_module, "analyze_upload", explode)

    response = upload(make_client())

    assert_error(response, 500, "internal_error")
    assert "ValueError" in caplog.text
    assert "Alice" not in caplog.text and "Alice" not in response.text


def test_no_response_reveals_where_the_database_lives(tmp_path):
    db = tmp_path / "secret-folder" / "analyses.db"
    client = make_client(store=SqliteAnalysisRepository(db))
    analysis_id = upload(client).json()["analysis_id"]

    responses = [
        client.get("/api/health"), client.get("/api/results"),
        client.get(f"/api/results/{analysis_id}"), client.get(f"/api/results/{analysis_id}/report"),
        client.get("/api/results/" + "0" * 32), client.delete("/api/results/" + "0" * 32),
        client.get("/api/nope"), client.post("/api/health"), upload(client, b"\x00\x01binary"),
        upload(client, b""), client.get("/api/results?limit=abc"),
    ]
    for response in responses:
        assert "secret-folder" not in response.text and str(tmp_path) not in response.text
        assert "sqlite" not in response.text.lower() and "Traceback" not in response.text


# -- resource limits ---------------------------------------------------------------------------------

@pytest.fixture()
def parse_counter(monkeypatch):
    """Count how many request bodies reach the multipart parser."""
    from starlette.formparsers import MultiPartParser

    calls = []
    original = MultiPartParser.parse

    async def counting(self):
        calls.append(1)
        return await original(self)

    monkeypatch.setattr(MultiPartParser, "parse", counting)
    return calls


def _hold_analyses(monkeypatch):
    """Make every analysis wait until released; returns (entered, release)."""
    import src.web.app as app_module

    real = app_module.analyze_upload
    entered = threading.Semaphore(0)
    release = threading.Event()

    def gated(*args, **kwargs):
        entered.release()
        assert release.wait(timeout=20)
        return real(*args, **kwargs)

    monkeypatch.setattr(app_module, "analyze_upload", gated)
    return entered, release


def test_surplus_uploads_are_refused_with_503_before_their_body_is_parsed(monkeypatch, parse_counter):
    entered, release = _hold_analyses(monkeypatch)
    client = make_client(dataclasses.replace(Settings(), max_concurrent_uploads=2))
    first_wave = []
    threads = [threading.Thread(target=lambda: first_wave.append(upload(client).status_code))
               for _ in range(2)]
    for thread in threads:
        thread.start()
    assert entered.acquire(timeout=10) and entered.acquire(timeout=10)  # both are inside
    assert len(parse_counter) == 2

    refused = [upload(client, headers={"Origin": ORIGIN}) for _ in range(3)]
    health = client.get("/api/health")
    listing = client.get("/api/results")

    release.set()
    for thread in threads:
        thread.join(timeout=20)

    for response in refused:
        assert_error(response, 503, "busy")
        assert response.json()["error"]["details"] == {"max_concurrent_uploads": 2}
        assert response.headers["retry-after"] == "2"
        assert response.headers["access-control-allow-origin"] == ORIGIN  # readable by the app
        assert response.headers["x-frame-options"] == "DENY"
    assert len(parse_counter) == 2, "a refused upload's body reached the multipart parser"
    assert health.status_code == 200 and listing.status_code == 200  # only uploads are limited
    assert first_wave == [201, 201]  # nobody who was admitted is hurt
    assert client.get("/api/results").json()["total"] == 2  # and the refused ones left no trace


def test_the_permit_is_released_after_every_way_an_upload_can_end(monkeypatch):
    import src.web.app as app_module

    client = make_client(dataclasses.replace(Settings(), max_concurrent_uploads=1))
    real = app_module.analyze_upload

    endings = [
        ("empty file", lambda: upload(client, b""), 400),
        ("binary file", lambda: upload(client, b"\x00\x01\x02 not text"), 415),
        ("too many lines", lambda: upload(client, b"a\n" * (2 * 1024 * 1024)), 413),
        ("bad redact value", lambda: upload(client, fields={"redact": "maybe"}), 400),
        ("no file part", lambda: client.post("/api/analyze", data={"redact": "true"}), 400),
        ("broken multipart", lambda: client.post(
            "/api/analyze", content=b"not multipart at all",
            headers={"Content-Type": "multipart/form-data; boundary=x"}), 400),
        ("body over the byte limit", lambda: upload(
            make_client(dataclasses.replace(Settings(), max_upload_bytes=100_000,
                                            max_concurrent_uploads=1)), b"x" * 400_000), 413),
        ("success", lambda: upload(client), 201),
    ]
    for name, send, expected in endings:
        response = send()
        assert response.status_code == expected, name
        # With a limit of 1, a leaked permit would make this next upload a 503.
        assert upload(client).status_code == 201, f"permit not released after: {name}"

    def explode(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(app_module, "analyze_upload", explode)
    assert_error(upload(client), 500, "internal_error")
    monkeypatch.setattr(app_module, "analyze_upload", real)
    assert upload(client).status_code == 201, "permit not released after an exception"


def test_the_byte_limit_still_cuts_an_oversized_upload_off_while_it_streams():
    settings = dataclasses.replace(Settings(), max_upload_bytes=100_000)
    client = make_client(settings)

    response = upload(client, b"x" * 400_000)

    assert_error(response, 413, "file_too_large")
    assert client.get("/api/results").json()["total"] == 0


# --- upload timeouts (HTTP level: the real app, driven with a slow request body) ---------------------

import asyncio  # noqa: E402

_BOUNDARY = "btlaboundary"


def _multipart(log=LOG_WITH_MAC):
    return (
        f"--{_BOUNDARY}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"bt.log\"\r\n"
        f"Content-Type: text/plain\r\n\r\n".encode() + log + f"\r\n--{_BOUNDARY}--\r\n".encode()
    )


async def _slow_post(app, chunks, path="/api/analyze", headers=()):
    """POST ``chunks`` to the real app, ``[(delay, bytes)]``, then go silent if the body is incomplete.

    Returns (status, parsed JSON body or raw bytes). The final chunk is sent with ``more_body``
    False only when ``chunks`` ends with ``None`` as its payload marker (see callers).
    """
    queue = list(chunks)
    sent = []

    async def receive():
        if queue:
            delay, payload, more = queue.pop(0)
            await asyncio.sleep(delay)
            return {"type": "http.request", "body": payload, "more_body": more}
        await asyncio.Event().wait()  # the client has gone silent

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
        "scheme": "http", "path": path, "raw_path": path.encode(), "root_path": "", "query_string": b"",
        "client": ("127.0.0.1", 50000), "server": ("localhost", 8000),
        "headers": [(b"host", b"localhost"),
                    (b"content-type", f"multipart/form-data; boundary={_BOUNDARY}".encode()),
                    *headers],
    }
    await app(scope, receive, send)
    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return start["status"], dict(start["headers"]), body


def _timeout_settings(**overrides):
    return dataclasses.replace(
        Settings(), upload_idle_timeout_seconds=1, upload_total_timeout_seconds=2,
        max_concurrent_uploads=1, **overrides)


def _count_analyses(monkeypatch):
    import src.web.app as app_module

    calls = []
    real = app_module.analyze_upload

    def counting(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(app_module, "analyze_upload", counting)
    return calls


def test_a_stalled_upload_gets_408_and_is_never_analysed_or_stored(monkeypatch):
    calls = _count_analyses(monkeypatch)
    app = create_app(_timeout_settings())
    half = _multipart()[:40]

    status, headers, body = asyncio.run(asyncio.wait_for(
        _slow_post(app, [(0, half, True)]), timeout=15))

    assert status == 408
    error = json.loads(body)["error"]
    assert error["code"] == "request_timeout"
    assert error["details"] == {"reason": "idle", "timeout_seconds": 1}
    assert headers[b"connection"] == b"close"
    assert calls == []  # the analysis never ran
    client = TestClient(app, base_url="http://localhost")
    assert client.get("/api/results").json()["total"] == 0  # and nothing was stored


def test_a_trickling_upload_gets_408_total(monkeypatch):
    calls = _count_analyses(monkeypatch)
    app = create_app(_timeout_settings())
    body = _multipart()
    chunks = [(0.4, bytes([b]), True) for b in body[:30]]  # a byte every 0.4 s: never idle for 1 s

    status, _, raw = asyncio.run(asyncio.wait_for(_slow_post(app, chunks), timeout=15))

    assert status == 408
    assert json.loads(raw)["error"]["details"] == {"reason": "total", "timeout_seconds": 2}
    assert calls == []
    assert TestClient(app, base_url="http://localhost").get("/api/results").json()["total"] == 0


def test_the_permit_is_free_after_a_timeout_and_other_endpoints_stay_available(monkeypatch):
    calls = _count_analyses(monkeypatch)
    app = create_app(_timeout_settings())
    client = TestClient(app, base_url="http://localhost")

    async def scenario():
        stalled = asyncio.ensure_future(_slow_post(app, [(0, _multipart()[:40], True)]))
        await asyncio.sleep(0.3)  # the stalled upload now holds the only permit
        busy = await _slow_post(app, [(0, _multipart(), False)])
        timed_out = await stalled
        return busy, timed_out

    busy, timed_out = asyncio.run(asyncio.wait_for(scenario(), timeout=15))

    assert busy[0] == 503 and timed_out[0] == 408
    assert client.get("/api/health").status_code == 200
    assert upload(client).status_code == 201  # a leaked permit would make this a 503
    assert calls == [1]  # only the good upload was analysed


def test_a_normal_slow_upload_within_the_limits_is_analysed(monkeypatch):
    calls = _count_analyses(monkeypatch)
    app = create_app(_timeout_settings())
    body = _multipart()
    third = len(body) // 3
    chunks = [(0.3, body[:third], True), (0.3, body[third:2 * third], True), (0.3, body[2 * third:], False)]

    status, _, raw = asyncio.run(asyncio.wait_for(_slow_post(app, chunks), timeout=15))

    assert status == 201
    assert json.loads(raw)["total_entries"] == 3
    assert calls == [1]


def test_the_default_timeouts_do_not_affect_ordinary_uploads(client):
    assert upload(client).status_code == 201


# --- the guard's refusals are readable by a page on a listed origin ----------------------------------

def _refused_host(origin):
    app = create_app(dataclasses.replace(Settings(), cors_origins=(ORIGIN,)))
    client = TestClient(app, base_url="http://localhost")
    headers = {"Host": "rebound.example"}
    if origin:
        headers["Origin"] = origin
    return client.get("/api/health", headers=headers)


def test_a_wrong_host_is_refused_with_cors_headers_for_a_listed_origin_only():
    listed = _refused_host(ORIGIN)
    unlisted = _refused_host("http://evil.example")
    no_origin = _refused_host(None)

    for response in (listed, unlisted, no_origin):
        assert_error(response, 403, "forbidden")
        assert response.json()["error"]["details"] == {"reason": "host"}
    assert listed.headers["access-control-allow-origin"] == ORIGIN
    assert listed.headers["vary"] == "Origin"
    assert "retry-after" in listed.headers["access-control-expose-headers"].lower()
    for response in (unlisted, no_origin):  # the rebinding page learns nothing from it
        assert "access-control-allow-origin" not in response.headers
        assert "access-control-expose-headers" not in response.headers


def test_a_cross_site_write_is_refused_without_cors_headers():
    client = make_client(dataclasses.replace(Settings(), cors_origins=(ORIGIN,)))

    response = upload(client, headers={"Origin": "http://evil.example"})

    assert_error(response, 403, "forbidden")
    assert response.json()["error"]["details"] == {"reason": "origin"}
    assert "access-control-allow-origin" not in response.headers


def test_a_preflight_to_a_wrong_host_is_still_refused_not_answered_by_cors():
    app = create_app(dataclasses.replace(Settings(), cors_origins=(ORIGIN,)))
    client = TestClient(app, base_url="http://localhost")

    response = client.options("/api/analyze", headers={
        "Host": "rebound.example", "Origin": "http://evil.example",
        "Access-Control-Request-Method": "POST"})

    assert_error(response, 403, "forbidden")
    assert "access-control-allow-methods" not in response.headers


def test_a_wrong_host_is_refused_for_the_static_site_too(site):
    client = TestClient(create_app(Settings(), web_dir=site), base_url="http://localhost")

    refused = client.get("/", headers={"Host": "rebound.example"})
    allowed = client.get("/")

    assert_error(refused, 403, "forbidden")
    assert "the site" in allowed.text


def test_retry_after_is_readable_by_a_page_on_a_listed_origin():
    import src.web.app as app_module  # noqa: F401  (the 503 comes from the admission middleware)

    app = create_app(dataclasses.replace(Settings(), max_concurrent_uploads=1,
                                         upload_idle_timeout_seconds=1,
                                         upload_total_timeout_seconds=2))

    async def scenario():
        stalled = asyncio.ensure_future(_slow_post(app, [(0, _multipart()[:40], True)]))
        await asyncio.sleep(0.3)
        busy = await _slow_post(app, [(0, _multipart(), False)],
                                headers=[(b"origin", ORIGIN.encode())])
        await stalled
        return busy

    status, headers, _ = asyncio.run(asyncio.wait_for(scenario(), timeout=15))

    assert status == 503
    assert headers[b"retry-after"] == b"2"
    assert headers[b"access-control-allow-origin"] == ORIGIN.encode()
    assert b"Retry-After" in headers[b"access-control-expose-headers"]


def test_health_limits_keep_exactly_the_agreed_keys():
    # The frontend's live contract check compares this key set exactly, so a new key (for example
    # max_lines) must be agreed with the frontend first; see the contract changelog.
    limits = make_client().get("/api/health").json()["limits"]

    assert set(limits) == {"max_upload_bytes", "max_line_length", "max_result_entries",
                           "max_stored_results", "result_ttl_seconds"}
