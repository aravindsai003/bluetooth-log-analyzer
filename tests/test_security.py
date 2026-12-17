"""Regression tests for the Phase 3 security and privacy audit.

Each group names the risk it guards against. Nothing here needs FastAPI: the
HTTP-level versions of these checks are in ``tests/test_api.py`` (CI only).
"""

import asyncio
import dataclasses
import json
import os
import re
import sqlite3
import stat
import sys
import time
from pathlib import Path

import pytest

from src.config import ConfigError, Settings
from src.contract import CODE_FORBIDDEN, ERROR_STATUS
from src.file_store import FileResultStore
from src.privacy import redact_macs
from src.service import UploadError, analyze_upload, sanitize_filename
from src.storage.sqlite_repository import SqliteAnalysisRepository
from src.web import errors
from src.web.admission import UploadAdmissionMiddleware
from src.web import __main__ as launcher
from src.web.guard import (
    RequestGuardMiddleware,
    host_allowed,
    host_name,
    origin_allowed,
)
from tests.asgi_utils import call_asgi

SAMPLES = Path(__file__).resolve().parent.parent / "sample_logs"
MAC = "AA:BB:CC:DD:EE:FF"


def _sample() -> bytes:
    return (SAMPLES / "dmesg_sample.log").read_bytes()


# --- privacy: MAC addresses in every form BlueZ writes -----------------------------

@pytest.mark.parametrize("text", [
    "Device AA:BB:CC:DD:EE:FF connected",
    "Device AA-BB-CC-DD-EE-FF connected",
    "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF/sep1",  # BlueZ D-Bus object path
    "dev_aa_bb_cc_dd_ee_ff",
    "capture_AA:BB:CC:DD:EE:FF.log",
])
def test_every_mac_form_bluez_writes_is_masked(text):
    masked = redact_macs(text)

    assert "<MAC>" in masked
    assert not re.search(r"(?i)aa.bb.cc.dd.ee.ff", masked)


def test_a_bluetooth_uuid_is_not_mistaken_for_an_address():
    uuid_line = "profile 0000110b-0000-1000-8000-00805f9b34fb registered"

    assert redact_macs(uuid_line) == uuid_line


def test_dates_and_counters_are_left_alone():
    for text in ("2026-12-12-18-54-30", "2026_12_12_18_54_30", "cpu 1_2_3_4_5_6"):
        assert redact_macs(text) == text


def test_underscore_address_is_masked_in_the_whole_result_and_report():
    log = f"<3>[    1.0] bluetoothd: /org/bluez/hci0/dev_{MAC.replace(':', '_')} failed\n".encode()

    record = analyze_upload(log, "dev_AA_BB_CC_DD_EE_FF.log")
    everything = str(record.result) + record.report_markdown

    assert "AA_BB_CC_DD_EE_FF" not in everything
    assert "<MAC>" in everything


# --- file names: traversal, invisible characters, injection ------------------------

@pytest.mark.parametrize("raw, expected", [
    ("../../etc/passwd", "passwd"),
    ("..\\..\\windows\\system32", "system32"),
    ("/abs/path.log", "path.log"),
    ("C:\\x\\y.log", "y.log"),
    ("", "uploaded-log"),
    (None, "uploaded-log"),
    ("..", "uploaded-log"),
    (".", "uploaded-log"),
    ("....", "uploaded-log"),
    ("x\x00y.log", "xy.log"),
])
def test_file_names_cannot_name_a_path(raw, expected):
    assert sanitize_filename(raw) == expected


@pytest.mark.parametrize("raw", [
    "log\u202egpj.exe",   # right-to-left override: shows as "log" + reversed text
    "line1\u2028line2",    # line separator
    "para\u2029graph",
    "a\x85b",              # next line
    "zero\u200bwidth",
    "\udc80bad.log",       # lone surrogate: cannot be stored as UTF-8
])
def test_invisible_and_separator_characters_are_removed_from_file_names(raw):
    cleaned = sanitize_filename(raw)

    assert all(ch.isprintable() for ch in cleaned)
    cleaned.encode("utf-8")  # storable


def test_file_name_length_is_capped_and_addresses_are_masked():
    assert len(sanitize_filename("a" * 5000)) == 255
    assert sanitize_filename(f"{MAC}.log") == "<MAC>.log"
    assert sanitize_filename("dev_AA_BB_CC_DD_EE_FF.log") == "dev_<MAC>.log"


def test_a_hostile_file_name_is_stored_safely_in_both_stores(tmp_path):
    record = analyze_upload(_sample(), "../../etc/\u202epasswd\udc80.log")
    sqlite_repo = SqliteAnalysisRepository(tmp_path / "h.db")
    file_store = FileResultStore(tmp_path / "files")

    sqlite_repo.save(record)
    file_store.save(record)

    assert sqlite_repo.get(record.analysis_id).result["source"] == record.result["source"]
    assert file_store.get(record.analysis_id).result["source"] == "passwd.log"
    assert not (tmp_path.parent / "etc").exists()
    assert sorted(p.name for p in (tmp_path / "files").iterdir()) == [
        f"{record.analysis_id}.json"
    ]


# --- report: untrusted text stays inside code spans ---------------------------------

def test_a_source_name_cannot_inject_markdown_or_html_into_the_report():
    import json

    line = json.dumps({
        "__REALTIME_TIMESTAMP": "1700000000000000",
        "PRIORITY": "3",
        "SYSLOG_IDENTIFIER": "[click](http://evil.example)<img src=x onerror=alert(1)>`tick`",
        "MESSAGE": "Bluetooth: hci0: command timeout",
    })

    report = analyze_upload(line.encode(), "j.json").report_markdown

    by_source = next(l for l in report.splitlines() if l.startswith("Entries by source"))
    assert by_source.count("`") == 2  # one code span; the backtick in the name was neutralised
    start, end = by_source.index("`"), by_source.rindex("`")
    assert "[click]" in by_source[start:end] and "<img" in by_source[start:end]
    assert "[click]" not in by_source[:start] and "<img" not in by_source[:start]


# --- resource exhaustion: floods of tiny lines --------------------------------------

def test_a_flood_of_tiny_lines_is_refused_quickly():
    started = time.monotonic()
    with pytest.raises(UploadError) as raised:
        analyze_upload(b"a\n" * (5 * 1024 * 1024 // 2), "flood.log")

    assert raised.value.code == "file_too_large"
    assert raised.value.details == {"max_lines": Settings().max_lines}
    assert time.monotonic() - started < 2  # was about 13 s and 700 MB before the limit


def test_the_line_limit_is_exact_and_counts_each_line_break_once():
    settings = dataclasses.replace(Settings(), max_lines=50)
    line = b"[    1.000000] Bluetooth: hci0: command 0x0c03 tx timeout"

    assert analyze_upload(b"\n".join([line] * 50), "a.log", settings=settings)
    assert analyze_upload(b"\r\n".join([line] * 50) + b"\r\n", "b.log", settings=settings)
    with pytest.raises(UploadError):
        analyze_upload(b"\n".join([line] * 51), "c.log", settings=settings)
    with pytest.raises(UploadError):
        analyze_upload(b"\r".join([line] * 51), "d.log", settings=settings)


def test_the_line_limit_is_configurable_and_validated():
    assert Settings.from_env({"BTLA_MAX_LINES": "1000"}).max_lines == 1000
    for bad in ("0", "-5", "many", "5000001"):
        with pytest.raises(ConfigError, match="BTLA_MAX_LINES"):
            Settings.from_env({"BTLA_MAX_LINES": bad})


def test_binary_and_non_utf8_uploads_are_still_rejected():
    for data, code in ((b"abc\x00def\n", "unsupported_file_content"),
                       (b"\xff\xfe" * 500, "unsupported_file_content"),
                       (b"   \n\n", "empty_file")):
        with pytest.raises(UploadError) as raised:
            analyze_upload(data, "x.log")
        assert raised.value.code == code


# --- the redact=false risk is stated, not silent --------------------------------------

def test_redact_false_adds_an_explicit_warning_and_redact_true_does_not():
    masked = analyze_upload(_sample(), "a.log").result["warnings"]
    raw = analyze_upload(_sample(), "a.log", redact=False).result["warnings"]

    assert not [w for w in masked if w["code"] == "unredacted"]
    (note,) = [w for w in raw if w["code"] == "unredacted"]
    assert "NOT masked" in note["message"] and "history" in note["message"]


# --- databases and files: permissions, injection, error text ------------------------------

def _mode(path: Path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


@pytest.fixture()
def typical_umask():
    previous = os.umask(0o022)  # new files would default to 0644
    yield
    os.umask(previous)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_database_folder_file_and_sqlite_sidecars_are_private(tmp_path, typical_umask):
    repo = SqliteAnalysisRepository(tmp_path / "new" / "a.db")
    record = analyze_upload(_sample(), "a.log")
    repo.save(record)
    reader = sqlite3.connect(repo.path)  # an open reader keeps the -wal and -shm files alive
    try:
        reader.execute("SELECT COUNT(*) FROM analyses").fetchall()
        repo.save(analyze_upload(_sample(), "b.log"))
        files = {p.name: _mode(p) for p in repo.path.parent.iterdir()}
    finally:
        reader.close()

    assert _mode(repo.path.parent) == 0o700
    assert files["a.db"] == 0o600
    assert files.get("a.db-wal", 0o600) == 0o600
    assert files.get("a.db-shm", 0o600) == 0o600
    assert {"a.db-wal", "a.db-shm"} <= set(files), "the sidecars were not exercised"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_an_existing_loose_database_file_is_tightened(tmp_path, typical_umask):
    folder = tmp_path / "loose"
    folder.mkdir()
    (folder / "b.db").touch()
    os.chmod(folder / "b.db", 0o644)

    SqliteAnalysisRepository(folder / "b.db").save(analyze_upload(_sample(), "a.log"))

    assert _mode(folder / "b.db") == 0o600


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_file_store_files_and_folder_are_private(tmp_path, typical_umask):
    store = FileResultStore(tmp_path / "fs")
    record = analyze_upload(_sample(), "a.log")
    store.save(record)

    assert _mode(tmp_path / "fs") == 0o700
    assert _mode(tmp_path / "fs" / f"{record.analysis_id}.json") == 0o600


@pytest.mark.parametrize("hostile_id", [
    "' OR 1=1 --", "x'; DROP TABLE analyses; --", "../../etc/passwd", "a" * 32 + "\n", "%" * 32,
])
def test_hostile_ids_never_reach_a_query_or_a_path(tmp_path, hostile_id):
    repo = SqliteAnalysisRepository(tmp_path / "q.db")
    store = FileResultStore(tmp_path / "files")
    record = analyze_upload(_sample(), "a.log")
    repo.save(record)
    store.save(record)

    for target in (repo, store):
        assert target.get(hostile_id) is None
        assert target.delete(hostile_id) is False
    assert repo.get(record.analysis_id) is not None  # the table survived
    assert len(list((tmp_path / "files").iterdir())) == 1


def test_describe_failure_never_contains_the_exception_message():
    secret = f"hci0 connected to {MAC} name=Alice's AirPods /home/alice/log.txt"

    try:
        try:
            raise ValueError(secret)
        except ValueError as inner:
            raise RuntimeError(secret) from inner
    except RuntimeError as exc:
        description = errors.describe_failure(exc)

    assert "RuntimeError" in description and "ValueError" in description
    assert "test_security.py" in description  # where, so it can still be debugged
    for fragment in ("AA:BB", "Alice", "/home", "hci0"):
        assert fragment not in description


def test_the_generic_error_response_names_nothing_internal():
    status, body = errors.internal_error_response()

    assert status == 500
    text = str(body)
    for fragment in ("Traceback", "sqlite", "/home", ".py", "SELECT"):
        assert fragment not in text


# --- exposure: Host and Origin checks ----------------------------------------------------

async def _ok_app(scope, receive, send):
    await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]})
    await send({"type": "http.response.body", "body": b"ok"})


def _guarded(hosts=("localhost", "127.0.0.1", "::1"), origins=("http://localhost:8080",)):
    return RequestGuardMiddleware(_ok_app, allowed_hosts=hosts, allowed_origins=origins)


def _call(method, headers, **kwargs):
    return call_asgi(_guarded(**kwargs), method=method, path="/api/results", headers=headers)


@pytest.mark.parametrize("header, name", [
    ("localhost:8000", "localhost"), ("LOCALHOST", "localhost"), ("127.0.0.1:8000", "127.0.0.1"),
    ("[::1]:8000", "::1"), ("[::1]", "::1"), ("::1", "::1"), ("Example.COM:9", "example.com"),
])
def test_host_names_are_read_without_port_or_brackets(header, name):
    assert host_name(header) == name


@pytest.mark.parametrize("host", [
    "localhost", "localhost:8000", "127.0.0.1:8000", "[::1]:8000",
])
def test_this_computer_is_always_reachable_by_its_usual_names(host):
    assert _call("GET", [("host", host)]).status == 200


@pytest.mark.parametrize("host", [
    "evil.example", "evil.example:8000", "localhost.evil.example", "127.0.0.1.evil.example",
    "192.168.1.5:8000", "0.0.0.0:8000", "",
])
def test_dns_rebinding_hosts_are_refused_for_every_method(host):
    for method in ("GET", "POST", "DELETE", "OPTIONS"):
        response = _call(method, [("host", host)])

        assert response.status == ERROR_STATUS[CODE_FORBIDDEN] == 403
        body = response.json()["error"]
        assert body["code"] == "forbidden" and body["details"] == {"reason": "host"}
        assert host not in response.body.decode() or host == ""  # nothing is echoed back


def test_a_request_without_a_host_header_is_refused():
    assert _call("GET", []).status == 403


def test_any_host_can_be_allowed_explicitly():
    assert _call("GET", [("host", "my-box.lan")], hosts=("*",)).status == 200
    assert _call("GET", [("host", "my-box.lan")], hosts=("my-box.lan",)).status == 200


@pytest.mark.parametrize("method", ["POST", "DELETE"])
def test_a_cross_site_write_is_refused_but_reads_and_non_browser_clients_are_not(method):
    hostile = [("host", "localhost:8000"), ("origin", "http://evil.example")]

    refused = _call(method, hostile)
    assert refused.status == 403
    assert refused.json()["error"]["details"] == {"reason": "origin"}

    assert _call("GET", hostile).status == 200  # reading is already blocked by CORS
    assert _call(method, [("host", "localhost:8000")]).status == 200  # curl, scripts, tests
    for odd_origin in ("null", "file://", "http://localhost:8000.evil.example"):
        assert _call(method, [("host", "localhost:8000"), ("origin", odd_origin)]).status == 403


@pytest.mark.parametrize("method", ["POST", "DELETE"])
def test_listed_and_same_origin_writes_are_accepted(method):
    listed = [("host", "localhost:8000"), ("origin", "http://localhost:8080")]
    own = [("host", "127.0.0.1:8000"), ("origin", "http://127.0.0.1:8000")]

    assert _call(method, listed).status == 200
    assert _call(method, own).status == 200


def test_origin_matching_helpers():
    assert origin_allowed("http://a.example", "localhost:1", ["http://a.example/"])
    assert origin_allowed("HTTP://A.EXAMPLE", "localhost:1", ["http://a.example"])
    assert origin_allowed("http://localhost:1", "localhost:1", [])
    assert not origin_allowed("http://localhost:2", "localhost:1", [])
    assert not origin_allowed("http://x.example", None, [])
    assert origin_allowed("http://anything", "localhost:1", ["*"])
    assert not host_allowed(None, ["localhost"]) and host_allowed(None, ["*"])


def test_every_response_forbids_framing_and_the_refusal_is_not_cacheable():
    ok = _call("GET", [("host", "localhost")])
    refused = _call("GET", [("host", "evil.example")])

    for response in (ok, refused):
        assert response.headers["x-frame-options"] == "DENY"
        assert response.headers["content-security-policy"] == "frame-ancestors 'none'"
        assert response.headers["referrer-policy"] == "no-referrer"
    assert refused.headers["cache-control"] == "no-store"


def test_a_header_the_app_already_set_is_not_duplicated():
    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"x-frame-options", b"SAMEORIGIN")]})
        await send({"type": "http.response.body", "body": b""})

    guarded = RequestGuardMiddleware(app, allowed_hosts=["localhost"], allowed_origins=[])
    response = call_asgi(guarded, method="GET", path="/", headers=[("host", "localhost")])

    assert response.headers["x-frame-options"] == "SAMEORIGIN"


# --- exposure: configuration ----------------------------------------------------------------

def test_default_host_settings_allow_this_computer_only():
    assert Settings().allowed_hosts == ("localhost", "127.0.0.1", "::1")
    assert Settings.from_env({}).allowed_hosts == ("localhost", "127.0.0.1", "::1")


def test_allowed_hosts_setting_is_parsed_and_validated():
    parsed = Settings.from_env({"BTLA_ALLOWED_HOSTS": " Box.LAN , [::1],, 10.0.0.5 "}).allowed_hosts
    assert parsed == ("box.lan", "::1", "10.0.0.5")
    assert Settings.from_env({"BTLA_ALLOWED_HOSTS": "*"}).allowed_hosts == ("*",)
    for bad in ("evil.example/path", "a b", "http://x", "x:80"):
        with pytest.raises(ConfigError, match="BTLA_ALLOWED_HOSTS"):
            Settings.from_env({"BTLA_ALLOWED_HOSTS": bad})


def test_wildcard_cors_is_refused_without_the_explicit_opt_in():
    with pytest.raises(ConfigError, match="any website"):
        Settings.from_env({"BTLA_CORS_ORIGINS": "*"})


# --- exposure: the launcher ----------------------------------------------------------------------

@pytest.mark.parametrize("host, loopback", [
    ("127.0.0.1", True), ("localhost", True), ("LOCALHOST", True), ("::1", True), ("[::1]", True),
    ("127.0.0.5", True),
    ("0.0.0.0", False), ("::", False), ("", False), ("192.168.1.5", False), ("10.0.0.2", False),
    ("example.com", False), ("127.0.0.1.evil.example", False),
])
def test_loopback_detection(host, loopback):
    assert launcher.is_loopback_host(host) is loopback


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.5", "example.com"])
def test_the_launcher_refuses_a_reachable_address_without_allow_remote(host, capsys):
    assert launcher.main(["--host", host]) == 2

    err = capsys.readouterr().err
    assert "--allow-remote" in err and "no login" in err


def test_allow_remote_opens_the_host_check_for_the_chosen_address_only():
    settings = Settings()

    specific = launcher.allow_remote_settings(settings, "192.168.1.5", env={})
    everything = launcher.allow_remote_settings(settings, "0.0.0.0", env={})
    explicit = launcher.allow_remote_settings(settings, "0.0.0.0", env={"BTLA_ALLOWED_HOSTS": "a.lan"})

    assert specific.allowed_hosts == ("localhost", "127.0.0.1", "::1", "192.168.1.5")
    assert everything.allowed_hosts == ("*",)
    assert explicit is settings  # the operator's own list is never overridden


def test_the_remote_warning_is_printed_for_every_non_local_address():
    for host in ("0.0.0.0", "192.168.1.5", "example.com"):
        assert launcher.startup_lines(host, 8000, api_only=False)[-1].startswith("WARNING")
    assert not any(l.startswith("WARNING") for l in launcher.startup_lines("127.0.0.1", 8000, False))


def _run(coroutine):
    """Run a scenario with a deadline, so a broken limiter fails the test instead of hanging it."""
    async def bounded():
        return await asyncio.wait_for(coroutine, timeout=10)

    return asyncio.run(bounded())


# --- admission control: surplus uploads are refused before their body is read ------------------------

class _Gate:
    """An application that holds every upload until released, and counts what it is asked to read."""

    def __init__(self):
        self.release = asyncio.Event()
        self.entered = 0

    async def __call__(self, scope, receive, send):
        if scope["path"] == "/api/analyze":
            self.entered += 1
            await receive()  # reading the body is what costs memory
            await self.release.wait()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})


async def _request(app, method="POST", path="/api/analyze"):
    """Run one request; returns (messages sent, how many times the body was read)."""
    sent, reads = [], [0]

    async def receive():
        reads[0] += 1
        return {"type": "http.request", "body": b"x" * 100, "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "method": method, "path": path, "headers": []}
    await app(scope, receive, send)
    return sent, reads[0]


def _status(sent):
    return sent[0]["status"]


def test_the_surplus_upload_is_refused_at_once_and_its_body_is_never_read():
    async def scenario():
        gate = _Gate()
        admission = UploadAdmissionMiddleware(gate, max_concurrent=2)
        admitted = [asyncio.ensure_future(_request(admission)) for _ in range(2)]
        while admission.in_flight < 2:
            await asyncio.sleep(0)

        refused_sent, refused_reads = await _request(admission)  # returns without waiting
        other = await _request(admission, "GET", "/api/health")  # not an upload
        other_post = await _request(admission, "POST", "/api/other")

        assert admission.in_flight == 2  # the refusal took no permit
        gate.release.set()
        done = await asyncio.gather(*admitted)
        return refused_sent, refused_reads, other, other_post, done, admission.in_flight, gate.entered

    refused_sent, refused_reads, other, other_post, done, in_flight, entered = _run(scenario())

    assert _status(refused_sent) == 503
    assert refused_reads == 0  # the body was never consumed
    headers = dict(refused_sent[0]["headers"])
    assert headers[b"retry-after"] == b"2" and headers[b"cache-control"] == b"no-store"
    body = json.loads(refused_sent[1]["body"])
    assert body == {"error": {"code": "busy", "message": body["error"]["message"],
                              "details": {"max_concurrent_uploads": 2}}}
    assert _status(other[0]) == 200 and _status(other_post[0]) == 200
    assert [_status(sent) for sent, _ in done] == [200, 200]
    assert in_flight == 0 and entered == 2  # the refused one never reached the application


def test_a_waiting_upload_is_not_queued_it_is_turned_away_deterministically():
    async def scenario():
        gate = _Gate()
        admission = UploadAdmissionMiddleware(gate, max_concurrent=1)
        first = asyncio.ensure_future(_request(admission))
        while admission.in_flight < 1:
            await asyncio.sleep(0)
        results = [await _request(admission) for _ in range(20)]
        gate.release.set()
        await first
        return results

    results = _run(scenario())

    assert all(_status(sent) == 503 and reads == 0 for sent, reads in results)


def test_permits_are_returned_after_success_error_exception_disconnect_and_cancellation():
    async def scenario():
        modes = {}

        async def app(scope, receive, send):
            mode = modes["current"]
            if mode == "exception":
                raise RuntimeError("boom")
            if mode == "error-response":
                await send({"type": "http.response.start", "status": 413, "headers": []})
                await send({"type": "http.response.body", "body": b""})
                return
            if mode == "disconnect":
                message = await receive()
                assert message["type"] == "http.disconnect"
                return  # the client left; the application gives up
            if mode == "hang":
                await asyncio.Event().wait()
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

        admission = UploadAdmissionMiddleware(app, max_concurrent=1)
        seen = {}

        async def receive_disconnect():
            return {"type": "http.disconnect"}

        for mode in ("success", "error-response", "disconnect"):
            modes["current"] = mode
            scope = {"type": "http", "method": "POST", "path": "/api/analyze", "headers": []}
            receive = receive_disconnect if mode == "disconnect" else None

            async def noop_send(message):
                pass

            await admission(scope, receive or receive_disconnect, noop_send)
            seen[mode] = admission.in_flight

        modes["current"] = "exception"
        try:
            await _request(admission)
        except RuntimeError:
            pass
        seen["exception"] = admission.in_flight

        modes["current"] = "hang"
        task = asyncio.ensure_future(_request(admission))
        while admission.in_flight < 1:
            await asyncio.sleep(0)
        sent_while_held, _ = await _request(admission)  # refused: the permit is taken
        task.cancel()  # the connection went away mid-request
        with pytest.raises(asyncio.CancelledError):
            await task
        seen["cancelled"] = admission.in_flight

        modes["current"] = "success"
        after, _ = await _request(admission)  # a leaked permit would make this a 503
        return seen, _status(sent_while_held), _status(after)

    seen, while_held, after = _run(scenario())

    assert seen == {"success": 0, "error-response": 0, "disconnect": 0, "exception": 0, "cancelled": 0}
    assert while_held == 503 and after == 200


def test_admission_never_blocks_the_event_loop():
    async def scenario():
        gate = _Gate()
        admission = UploadAdmissionMiddleware(gate, max_concurrent=1)
        held = asyncio.ensure_future(_request(admission))
        while admission.in_flight < 1:
            await asyncio.sleep(0)
        ticks = []

        async def ticker():
            for i in range(50):
                ticks.append(i)
                await asyncio.sleep(0)

        started = time.monotonic()
        await asyncio.gather(ticker(), *[_request(admission) for _ in range(50)])
        elapsed = time.monotonic() - started
        gate.release.set()
        await held
        return len(ticks), elapsed

    ticks, elapsed = _run(scenario())

    assert ticks == 50 and elapsed < 1


def test_admission_limit_is_validated_and_configurable():
    with pytest.raises(ValueError):
        UploadAdmissionMiddleware(_Gate(), max_concurrent=0)
    assert Settings().max_concurrent_uploads == 4
    assert Settings.from_env({"BTLA_MAX_CONCURRENT_UPLOADS": "8"}).max_concurrent_uploads == 8
    for bad in ("0", "-1", "many", "65"):
        with pytest.raises(ConfigError, match="BTLA_MAX_CONCURRENT_UPLOADS"):
            Settings.from_env({"BTLA_MAX_CONCURRENT_UPLOADS": bad})
    assert ERROR_STATUS["busy"] == 503


# --- upload timeouts: a slow body cannot hold an admission permit ------------------------------------

class _BodyReader:
    """Stands in for FastAPI: reads the whole body, then "analyses" it.

    A cut-off read (``http.disconnect`` before the body is complete) is answered with a 400,
    exactly as FastAPI does, which the middleware must replace with the real reason.
    """

    def __init__(self):
        self.analysed = 0
        self.chunks = 0

    async def __call__(self, scope, receive, send):
        if scope["path"] != "/api/analyze":
            await receive()
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"other"})
            return
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                await send({"type": "http.response.start", "status": 400, "headers": []})
                await send({"type": "http.response.body", "body": b"cut off"})
                return
            self.chunks += 1
            if not message.get("more_body", False):
                break
        self.analysed += 1  # only a complete body gets this far
        await send({"type": "http.response.start", "status": 201, "headers": []})
        await send({"type": "http.response.body", "body": b"stored"})


async def _upload(app, script, path="/api/analyze", stall_after=False):
    """Run an upload whose body arrives as ``script`` = [(delay_seconds, more_body), ...].

    With ``stall_after`` the client then goes silent (it never sends the rest, never hangs up).
    """
    sent = []
    queue = list(script)

    async def receive():
        if queue:
            delay, more = queue.pop(0)
            await asyncio.sleep(delay)
            return {"type": "http.request", "body": b"x" * 10, "more_body": more}
        await asyncio.Event().wait()  # silence

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "method": "POST", "path": path, "headers": []}
    await app(scope, receive, send)
    return sent


def _timeout_body(sent):
    return json.loads(sent[-1]["body"])["error"]


def test_a_client_that_stops_sending_hits_the_idle_timeout():
    async def scenario():
        reader = _BodyReader()
        admission = UploadAdmissionMiddleware(reader, 1, idle_timeout=0.2, total_timeout=5)
        started = asyncio.get_running_loop().time()
        sent = await _upload(admission, [(0, True)])  # one chunk, then silence
        return sent, reader, admission.in_flight, asyncio.get_running_loop().time() - started

    sent, reader, in_flight, took = _run(scenario())

    assert [m["type"] for m in sent] == ["http.response.start", "http.response.body"]  # one response
    assert sent[0]["status"] == 408
    headers = dict(sent[0]["headers"])
    assert headers[b"connection"] == b"close" and headers[b"cache-control"] == b"no-store"
    error = _timeout_body(sent)
    assert error["code"] == "request_timeout"
    assert error["details"] == {"reason": "idle", "timeout_seconds": 0.2}
    assert reader.analysed == 0 and in_flight == 0
    assert 0.15 < took < 2  # cut off by the idle timeout, not the total one


def test_a_client_that_never_sends_a_byte_is_also_cut_off():
    async def scenario():
        admission = UploadAdmissionMiddleware(_BodyReader(), 1, idle_timeout=0.2, total_timeout=5)
        return await _upload(admission, [])

    sent = _run(scenario())

    assert sent[0]["status"] == 408 and _timeout_body(sent)["details"]["reason"] == "idle"


def test_a_steady_trickle_hits_the_total_timeout_even_though_it_is_never_idle():
    async def scenario():
        reader = _BodyReader()
        admission = UploadAdmissionMiddleware(reader, 1, idle_timeout=0.3, total_timeout=0.6)
        sent = await _upload(admission, [(0.1, True)] * 50)  # a chunk every 100 ms, forever
        return sent, reader, admission.in_flight

    sent, reader, in_flight = _run(scenario())

    assert sent[0]["status"] == 408
    error = _timeout_body(sent)
    assert error["details"] == {"reason": "total", "timeout_seconds": 0.6}
    assert "took longer than" in error["message"]
    assert reader.analysed == 0 and in_flight == 0
    assert 2 <= reader.chunks < 10  # it was receiving, and was stopped in the middle


def test_a_slow_but_in_time_upload_succeeds():
    async def scenario():
        reader = _BodyReader()
        admission = UploadAdmissionMiddleware(reader, 1, idle_timeout=0.5, total_timeout=3)
        script = [(0.1, True)] * 4 + [(0.1, False)]
        return await _upload(admission, script), reader

    sent, reader = _run(scenario())

    assert sent[0]["status"] == 201 and sent[1]["body"] == b"stored"
    assert reader.analysed == 1


def test_waiting_for_the_client_to_disconnect_after_the_body_is_not_a_timeout():
    async def scenario():
        async def app(scope, receive, send):
            await receive()  # the whole body
            await asyncio.sleep(0.5)  # analysis takes longer than the idle timeout
            message = await receive()  # then wait to see whether the client hangs up
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": message["type"].encode()})

        admission = UploadAdmissionMiddleware(app, 1, idle_timeout=0.2, total_timeout=0.3)
        queue = [{"type": "http.request", "body": b"", "more_body": False}]

        async def receive():
            if queue:
                return queue.pop(0)
            await asyncio.sleep(0.6)
            return {"type": "http.disconnect"}

        sent = []

        async def send(message):
            sent.append(message)

        await admission({"type": "http", "method": "POST", "path": "/api/analyze", "headers": []},
                        receive, send)
        return sent

    sent = _run(scenario())

    assert sent[0]["status"] == 200 and sent[1]["body"] == b"http.disconnect"


def test_the_permit_is_free_again_after_a_timeout():
    async def scenario():
        reader = _BodyReader()
        admission = UploadAdmissionMiddleware(reader, 1, idle_timeout=0.3, total_timeout=5)
        stalled = asyncio.ensure_future(_upload(admission, [(0, True)]))
        while admission.in_flight < 1:
            await asyncio.sleep(0)
        refused = await _upload(admission, [(0, False)])  # the only permit is held by the stalled one
        timed_out = await stalled
        after = await _upload(admission, [(0, False)])  # a leaked permit would make this a 503
        return refused, timed_out, after, admission.in_flight, reader.analysed

    refused, timed_out, after, in_flight, analysed = _run(scenario())

    assert refused[0]["status"] == 503
    assert timed_out[0]["status"] == 408
    assert after[0]["status"] == 201
    assert in_flight == 0 and analysed == 1  # only the good upload was analysed


def test_a_timeout_releases_the_permit_when_the_application_fails_or_is_cancelled():
    async def scenario():
        mode = {"current": "raise"}

        async def app(scope, receive, send):
            await receive()
            message = await receive()  # the cut-off: the client "hung up"
            assert message["type"] == "http.disconnect"
            if mode["current"] == "raise":
                raise RuntimeError("the application fell over")
            await asyncio.Event().wait()  # "hang": never answers

        admission = UploadAdmissionMiddleware(app, 1, idle_timeout=0.2, total_timeout=5)
        raised = await _upload(admission, [(0, True)])  # the error after a timeout is not re-raised
        after_raise = admission.in_flight

        mode["current"] = "hang"
        task = asyncio.ensure_future(_upload(admission, [(0, True)]))
        while admission.in_flight < 1:
            await asyncio.sleep(0)
        await asyncio.sleep(0.4)  # past the idle timeout; the application still hangs
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return raised, after_raise, admission.in_flight

    raised, after_raise, after_cancel = _run(scenario())

    assert raised[0]["status"] == 408
    assert after_raise == 0 and after_cancel == 0


def test_timeouts_apply_to_the_analyze_upload_only():
    async def scenario():
        reader = _BodyReader()
        admission = UploadAdmissionMiddleware(reader, 1, idle_timeout=0.2, total_timeout=0.4)
        # Another path whose body arrives far slower than the idle timeout: untouched.
        other = await _upload(admission, [(0.5, False)], path="/api/other")
        get_sent = []

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            get_sent.append(message)

        await admission({"type": "http", "method": "GET", "path": "/api/analyze", "headers": []},
                        receive, send)
        return other, get_sent

    other, get_sent = _run(scenario())

    assert other[0]["status"] == 200  # slower than the idle timeout, but not an upload
    assert get_sent[0]["status"] == 201  # a GET is passed straight through (the reader answers it)


def test_waiting_on_a_slow_upload_does_not_block_the_event_loop():
    async def scenario():
        admission = UploadAdmissionMiddleware(_BodyReader(), 1, idle_timeout=0.4, total_timeout=5)
        upload = asyncio.ensure_future(_upload(admission, [(0, True)]))
        ticks, last, worst = 0, asyncio.get_running_loop().time(), 0.0
        while not upload.done():
            await asyncio.sleep(0.01)
            now = asyncio.get_running_loop().time()
            worst, last, ticks = max(worst, now - last), now, ticks + 1
        return ticks, worst

    ticks, worst = _run(scenario())

    assert ticks > 20 and worst < 0.2  # the loop kept running while the upload waited


def test_the_middleware_rejects_non_positive_timeouts():
    for kwargs in ({"idle_timeout": 0}, {"total_timeout": -1}):
        with pytest.raises(ValueError):
            UploadAdmissionMiddleware(_BodyReader(), 1, **kwargs)


def test_timeout_settings_have_documented_defaults_and_are_validated():
    defaults = Settings.from_env({})
    assert (defaults.upload_idle_timeout_seconds, defaults.upload_total_timeout_seconds) == (30, 300)
    custom = Settings.from_env({"BTLA_UPLOAD_IDLE_TIMEOUT_SECONDS": "5",
                                "BTLA_UPLOAD_TOTAL_TIMEOUT_SECONDS": "60"})
    assert (custom.upload_idle_timeout_seconds, custom.upload_total_timeout_seconds) == (5, 60)
    for env in (
        {"BTLA_UPLOAD_IDLE_TIMEOUT_SECONDS": "0"},
        {"BTLA_UPLOAD_IDLE_TIMEOUT_SECONDS": "3601"},
        {"BTLA_UPLOAD_TOTAL_TIMEOUT_SECONDS": "abc"},
        {"BTLA_UPLOAD_IDLE_TIMEOUT_SECONDS": "60", "BTLA_UPLOAD_TOTAL_TIMEOUT_SECONDS": "30"},
    ):
        with pytest.raises(ConfigError):
            Settings.from_env(env)


# --- the guard's refusals carry CORS headers for listed origins only ---------------------------------

from src.web.guard import CORS_EXPOSE_HEADERS, cors_headers_for_refusal  # noqa: E402


def test_the_exposed_headers_include_retry_after_and_are_shared():
    assert "Retry-After" in CORS_EXPOSE_HEADERS
    assert {"Location", "Content-Disposition"} <= set(CORS_EXPOSE_HEADERS)


def test_cors_headers_for_a_refusal_go_to_listed_origins_only():
    listed = dict(cors_headers_for_refusal("http://localhost:8080", ["http://localhost:8080"]))
    assert listed[b"access-control-allow-origin"] == b"http://localhost:8080"
    assert listed[b"vary"] == b"Origin"
    assert b"Retry-After" in listed[b"access-control-expose-headers"]

    assert cors_headers_for_refusal("http://evil.example", ["http://localhost:8080"]) == []
    assert cors_headers_for_refusal(None, ["http://localhost:8080"]) == []
    assert cors_headers_for_refusal("", ["*"]) == []
    # Matching ignores case and a trailing slash, like the Origin check does.
    assert cors_headers_for_refusal("HTTP://LOCALHOST:8080/", ["http://localhost:8080"]) != []
    # Never a prefix or substring match.
    assert cors_headers_for_refusal("http://localhost:8080.evil.example", ["http://localhost:8080"]) == []
    assert dict(cors_headers_for_refusal("http://x.example", ["*"]))[b"access-control-allow-origin"] == b"*"


def test_a_host_refusal_is_readable_from_a_listed_origin_and_not_from_others():
    guard = _guarded(origins=("http://localhost:8080",))

    listed = call_asgi(guard, method="GET", path="/api/results",
                       headers=[("host", "rebound.example"), ("origin", "http://localhost:8080")])
    other = call_asgi(guard, method="GET", path="/api/results",
                      headers=[("host", "rebound.example"), ("origin", "http://rebound.example")])

    assert listed.status == other.status == 403
    assert listed.json()["error"]["details"] == {"reason": "host"}
    assert listed.headers["access-control-allow-origin"] == "http://localhost:8080"
    assert "access-control-allow-origin" not in other.headers


def test_an_origin_refusal_never_gets_cors_headers():
    # The origin is refused *because* it is not listed, so it can never be given access.
    response = call_asgi(_guarded(), method="POST", path="/api/analyze",
                         headers=[("host", "localhost"), ("origin", "http://evil.example")])

    assert response.status == 403
    assert response.json()["error"]["details"] == {"reason": "origin"}
    assert not any(name.startswith("access-control") for name in response.headers)
