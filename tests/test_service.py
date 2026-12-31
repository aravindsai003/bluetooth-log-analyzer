"""Tests for src/service.py (framework-free analysis service)."""

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from src.config import Settings
from src.detectors import DEFAULT_RULES, rules_from_dicts
from src.service import (
    CODE_EMPTY_FILE,
    CODE_FILE_TOO_LARGE,
    CODE_NOT_TEXT,
    DEFAULT_FILENAME,
    SCHEMA_VERSION,
    AnalysisRecord,
    UploadError,
    analyze_upload,
    is_valid_analysis_id,
    new_analysis_id,
    sanitize_filename,
)

SAMPLE_DIR = Path(__file__).resolve().parent.parent / "sample_logs"
FIXED_NOW = datetime(2026, 12, 11, 5, 30, 0, tzinfo=timezone.utc)


def _sample(name):
    return (SAMPLE_DIR / name).read_bytes()


def _analyze(data, filename="bt.log", **kwargs):
    kwargs.setdefault("now", FIXED_NOW)
    return analyze_upload(data, filename, **kwargs)


# --- the happy path --------------------------------------------------------

def test_record_for_the_dmesg_sample():
    record = _analyze(_sample("dmesg_sample.log"), "dmesg_sample.log", analysis_id="a" * 32)
    result = record.result

    assert isinstance(record, AnalysisRecord)
    assert record.analysis_id == "a" * 32
    assert record.created_at == "2026-12-11T05:30:00Z"
    assert record.report_filename == "bluetooth-report-aaaaaaaa.md"
    assert result["schema_version"] == SCHEMA_VERSION
    assert result["analysis_id"] == "a" * 32
    assert result["redacted"] is True
    assert result["generated_at"] == "2026-12-11T05:30:00Z"
    assert result["source"] == "dmesg_sample.log"
    assert result["upload"] == {
        "size_bytes": len(_sample("dmesg_sample.log")),
        "unrecognised_lines": 0,
        "truncated_lines": 0,
    }
    assert result["total_entries"] == 12
    assert result["severity_counts"] == {"ERROR": 3, "WARNING": 2, "INFO": 7}
    assert result["time_span"] == {"first": "3.512345", "last": "25.000001"}
    assert result["finding_count"] == 4
    assert result["warnings"] == []
    assert result["report"] == {
        "available": True,
        "format": "markdown",
        "filename": "bluetooth-report-aaaaaaaa.md",
        "url": f"/api/results/{'a' * 32}/report",
    }


def test_findings_carry_category_severity_and_entries():
    result = _analyze(_sample("dmesg_sample.log")).result

    names = [f["rule"] for f in result["findings"]]
    assert names == [
        "hci_command_timeout", "hci_opcode_failed", "firmware_load_failure", "controller_reset",
    ]
    reset = result["findings"][-1]
    assert reset["category"] == "controller"
    assert reset["severity"] == "WARNING"
    assert reset["count"] == 2
    assert reset["advice"]
    assert reset["first_seen"]["message"] == "hci0: Retrying controller reset"
    assert reset["last_seen"]["message"] == "hci0: Controller reset complete"
    assert reset["first_seen"] == {
        "timestamp": "20.004455", "source": "Bluetooth",
        "message": "hci0: Retrying controller reset",
    }


def test_first_errors_are_limited_by_settings():
    data = b"".join(f"[ {i}.0] Bluetooth: error {i}\n".encode() for i in range(30))

    assert len(_analyze(data).result["first_errors"]) == 10
    assert len(_analyze(data, settings=Settings(max_errors=3)).result["first_errors"]) == 3


def test_markdown_report_is_produced_and_labelled_utc():
    record = _analyze(_sample("dmesg_sample.log"), "dmesg_sample.log")

    assert record.report_markdown.startswith("# Bluetooth Log Analysis Report")
    assert "- **Generated:** 2026-12-11 05:30:00 UTC" in record.report_markdown
    assert "- **Source:** `dmesg_sample.log`" in record.report_markdown
    assert "HCI command timeout" in record.report_markdown


def test_result_is_json_serialisable_and_round_trips():
    result = _analyze(_sample("journal_json_sample.log")).result

    assert json.loads(json.dumps(result)) == result


def test_structured_priorities_are_used():
    result = _analyze(_sample("journal_json_sample.log")).result

    assert result["severity_counts"] == {"ERROR": 2, "WARNING": 1, "INFO": 4}


def test_custom_rules_are_used():
    rules = rules_from_dicts(
        [{"name": "mine", "title": "Mine", "pattern": "tx timeout", "category": "custom"}]
    )

    result = _analyze(_sample("dmesg_sample.log"), rules=rules).result

    assert [(f["rule"], f["category"]) for f in result["findings"]] == [("mine", "custom")]


def test_default_rules_are_used_when_none_given():
    result = _analyze(_sample("dmesg_sample.log"), rules=None).result

    assert {f["rule"] for f in result["findings"]} <= {r.name for r in DEFAULT_RULES}


def test_created_time_is_converted_to_utc():
    ist = timezone(timedelta(hours=5, minutes=30))
    record = analyze_upload(
        _sample("dmesg_sample.log"), "x.log", now=datetime(2026, 12, 11, 11, 0, 0, tzinfo=ist)
    )

    assert record.created_at == "2026-12-11T05:30:00Z"


def test_ids_are_unique_32_char_hex_and_validated():
    ids = {new_analysis_id() for _ in range(50)}

    assert len(ids) == 50
    assert all(is_valid_analysis_id(i) for i in ids)
    assert _analyze(_sample("dmesg_sample.log")).analysis_id not in ids


@pytest.mark.parametrize(
    "value", ["", "abc", "A" * 32, "g" * 32, "a" * 31, "a" * 33, "../etc/passwd", "a" * 32 + "\n"],
)
def test_malformed_ids_are_rejected(value):
    assert not is_valid_analysis_id(value)


# --- upload validation -----------------------------------------------------

def test_empty_upload():
    with pytest.raises(UploadError) as info:
        _analyze(b"")

    assert info.value.code == CODE_EMPTY_FILE


@pytest.mark.parametrize("data", [b"   \n\n\t \r\n", b"\n"])
def test_whitespace_only_upload_counts_as_empty(data):
    with pytest.raises(UploadError) as info:
        _analyze(data)

    assert info.value.code == CODE_EMPTY_FILE


def test_too_large_upload_reports_limits():
    settings = Settings(max_upload_bytes=100)

    with pytest.raises(UploadError) as info:
        _analyze(b"x" * 101, settings=settings)

    assert info.value.code == CODE_FILE_TOO_LARGE
    assert info.value.details == {"max_bytes": 100, "received_bytes": 101}


def test_upload_exactly_at_the_limit_is_accepted():
    line = b"[ 1.0] Bluetooth: ok\n"
    record = _analyze(line, settings=Settings(max_upload_bytes=len(line)))

    assert record.result["total_entries"] == 1


def test_size_is_checked_before_content():
    with pytest.raises(UploadError) as info:
        _analyze(b"\x00" * 200, settings=Settings(max_upload_bytes=100))

    assert info.value.code == CODE_FILE_TOO_LARGE


@pytest.mark.parametrize(
    "data",
    [
        b"\x7fELF\x02\x01\x01\x00" + b"\x00" * 50,       # an executable
        "[ 1.0] Bluetooth: ok\n".encode("utf-16"),       # UTF-16 contains NUL bytes
        b"PK\x03\x04\x00\x00" + bytes(range(256)),       # a zip file
    ],
)
def test_binary_uploads_are_rejected(data):
    with pytest.raises(UploadError) as info:
        _analyze(data)

    assert info.value.code == CODE_NOT_TEXT


def test_mostly_invalid_utf8_is_rejected():
    with pytest.raises(UploadError) as info:
        _analyze(bytes([0xFF, 0xFE, 0xFD, 0xFC]) * 100)

    assert info.value.code == CODE_NOT_TEXT


def test_a_few_bad_bytes_are_tolerated_with_a_warning():
    data = b"[ 1.0] Bluetooth: bad byte \xff here\n" + b"[ 2.0] Bluetooth: fine\n" * 20

    result = _analyze(data).result

    assert result["total_entries"] == 21
    assert [w["code"] for w in result["warnings"]] == ["invalid_utf8"]


def test_utf8_bom_is_ignored():
    data = b"\xef\xbb\xbf[ 1.0] Bluetooth: Core ver 2.22\n"

    result = _analyze(data).result

    assert result["time_span"]["first"] == "1.0"
    assert result["upload"]["unrecognised_lines"] == 0


def test_upload_with_only_blank_and_whitespace_after_validation_is_empty():
    with pytest.raises(UploadError) as info:
        _analyze(b"   \xc2\xa0   \n")  # spaces and a non-breaking space

    assert info.value.code == CODE_EMPTY_FILE


def test_windows_and_old_mac_line_endings():
    data = b"[ 1.0] Bluetooth: a\r\n[ 2.0] Bluetooth: b\r[ 3.0] Bluetooth: c\n"

    assert _analyze(data).result["total_entries"] == 3


# --- long lines, odd content ----------------------------------------------

def test_overlong_lines_are_truncated_with_a_warning():
    data = b"[ 1.0] Bluetooth: " + b"x" * 500 + b"\n[ 2.0] Bluetooth: short\n"

    result = _analyze(data, settings=Settings(max_line_length=128)).result

    assert result["upload"]["truncated_lines"] == 1
    assert result["total_entries"] == 2
    warning = result["warnings"][0]
    assert warning["code"] == "truncated_lines"
    assert warning["count"] == 1


def test_unrecognised_lines_are_counted_and_warned_about():
    data = b"[ 1.0] Bluetooth: ok\nthis is not a log line\nneither is this\n"

    result = _analyze(data).result

    assert result["upload"]["unrecognised_lines"] == 2
    assert result["warnings"] == [{
        "code": "unrecognised_lines",
        "message": "2 line(s) were not in a recognised log format and were analysed as plain text.",
        "count": 2,
    }]


def test_content_with_no_log_lines_at_all_is_still_analysed_as_text():
    result = _analyze(b"just some words\n").result

    assert result["total_entries"] == 1
    assert result["upload"]["unrecognised_lines"] == 1


def test_html_or_script_content_is_kept_as_inert_text():
    data = b"<script>alert(1)</script>\n[ 1.0] Bluetooth: ok\n"

    result = _analyze(data).result

    assert result["total_entries"] == 2  # analysed as text, never executed
    assert json.loads(json.dumps(result)) == result


# --- privacy ---------------------------------------------------------------

def test_mac_addresses_never_appear_in_result_or_report():
    record = _analyze(_sample("journal_sample.log"), "journal_sample.log")

    combined = json.dumps(record.result) + record.report_markdown
    assert not re.search(r"(?i)\b(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}\b", combined)
    assert "<MAC>" in combined


def test_mac_addresses_in_the_file_name_are_masked():
    record = _analyze(_sample("dmesg_sample.log"), "capture AA:BB:CC:DD:EE:FF.log")

    assert record.result["source"] == "capture <MAC>.log"
    assert "AA:BB:CC:DD:EE:FF" not in record.report_markdown


# --- sanitize_filename -----------------------------------------------------

@pytest.mark.parametrize(
    "raw, expected",
    [
        ("dmesg.log", "dmesg.log"),
        ("C:\\Users\\me\\dmesg.log", "dmesg.log"),
        ("/home/me/../../etc/passwd", "passwd"),
        ("a/b/c.txt", "c.txt"),
        ("  spaced name.log  ", "spaced name.log"),
        ("bad\x00name\n.log", "badname.log"),
        ("../", DEFAULT_FILENAME),
        ("", DEFAULT_FILENAME),
        (None, DEFAULT_FILENAME),
        ("\x01\x02", DEFAULT_FILENAME),
    ],
)
def test_sanitize_filename(raw, expected):
    assert sanitize_filename(raw) == expected


def test_sanitize_filename_limits_length():
    assert len(sanitize_filename("a" * 1000 + ".log")) == 255


def test_a_hostile_file_name_cannot_reach_the_report_file_name():
    record = _analyze(_sample("dmesg_sample.log"), 'x"; rm -rf /\r\nSet-Cookie: a=b.log')

    assert re.fullmatch(r"bluetooth-report-[0-9a-f]{8}\.md", record.report_filename)


# --- performance guard -----------------------------------------------------

def test_builtin_patterns_have_no_unbounded_wildcards():
    """Unbounded '.*' / '.+' make matching quadratic on crafted long lines.

    An uploaded file could use that to keep the server busy, so built-in rules
    must use bounded repetition such as '.{0,200}'.
    """
    for rule in DEFAULT_RULES:
        assert ".*" not in rule.pattern.pattern, rule.name
        assert ".+" not in rule.pattern.pattern, rule.name


# --- entries[]: the log lines with severity and matched rules ---------------------

MAC = "AA:BB:CC:DD:EE:FF"


def _prio(level, message, second=1):
    """One line in `dmesg -r` format, which carries a real priority."""
    return f"<{level}>[{second:>5}.000000] Bluetooth: {message}"


def _log(*lines):
    return ("\n".join(lines) + "\n").encode()


def test_entries_mirror_the_log_in_order():
    data = _sample("dmesg_sample.log")
    result = _analyze(data).result

    assert result["entries_total"] == result["total_entries"] == 12
    assert result["entries_truncated"] is False
    assert len(result["entries"]) == 12
    raw_stamps = re.findall(r"\[\s*([\d.]+)\]", data.decode())  # read straight from the file text
    assert [e["timestamp"] for e in result["entries"]] == raw_stamps
    for entry in result["entries"]:
        assert set(entry) == {"timestamp", "source", "message", "severity", "rules"}
        assert entry["severity"] in {"ERROR", "WARNING", "INFO"}
    counts = {s: sum(e["severity"] == s for e in result["entries"]) for s in ("ERROR", "WARNING", "INFO")}
    assert counts == result["severity_counts"]


def test_entries_carry_the_rules_they_matched():
    result = _analyze(_sample("dmesg_sample.log")).result

    by_rule = {}
    for entry in result["entries"]:
        for rule in entry["rules"]:
            by_rule[rule] = by_rule.get(rule, 0) + 1
    # Every finding's count equals the number of entries that name its rule.
    assert by_rule == {f["rule"]: f["count"] for f in result["findings"]}
    assert result["findings"]  # the sample really has findings


def test_identical_lines_each_keep_their_rules():
    line = _prio(3, "hci0: command 0x0c03 tx timeout")
    result = _analyze(_log(line, line, _prio(6, "all fine", 2))).result

    assert [e["rules"] for e in result["entries"]] == [["hci_command_timeout"], ["hci_command_timeout"], []]


def test_an_entry_can_match_more_than_one_rule():
    rules = rules_from_dicts([
        {"name": "one", "title": "One", "pattern": "banana", "advice": "a"},
        {"name": "two", "title": "Two", "pattern": "split", "advice": "b"},
    ])

    result = _analyze(_log(_prio(6, "banana split")), rules=rules).result

    assert result["entries"][0]["rules"] == ["one", "two"]


def test_entries_are_capped_with_errors_then_warnings_then_the_rest():
    lines = []
    for i in range(10):
        lines.append(_prio(6, f"info {i}", i * 3))
        if i == 2:
            lines.append(_prio(4, "warn A", 100))
        if i == 4:
            lines.append(_prio(3, "error A", 101))
        if i == 6:
            lines.append(_prio(4, "warn B", 102))
        if i == 8:
            lines.append(_prio(3, "error B", 103))
    settings = Settings(max_result_entries=5)

    result = _analyze(_log(*lines), settings=settings).result

    assert result["entries_total"] == result["total_entries"] == 14
    assert result["entries_truncated"] is True
    messages = [e["message"] for e in result["entries"]]
    # 2 errors + 2 warnings + the first info line, kept in log order
    assert messages == ["info 0", "warn A", "error A", "warn B", "error B"]
    # Statistics still count everything
    assert result["severity_counts"] == {"ERROR": 2, "WARNING": 2, "INFO": 10}


def test_errors_alone_over_the_cap_keep_the_earliest_errors():
    lines = [_prio(3, f"error {i}", i) for i in range(8)] + [_prio(4, "a warning", 50)]

    result = _analyze(_log(*lines), settings=Settings(max_result_entries=3)).result

    assert [e["message"] for e in result["entries"]] == ["error 0", "error 1", "error 2"]
    assert result["entries_truncated"] is True


def test_exactly_at_the_cap_is_not_truncated():
    lines = [_prio(6, f"info {i}", i) for i in range(5)]

    result = _analyze(_log(*lines), settings=Settings(max_result_entries=5)).result

    assert len(result["entries"]) == 5
    assert result["entries_truncated"] is False


# --- redact on / off ---------------------------------------------------------------

def _mac_log():
    return _log(
        _prio(3, f"hci0: command 0x0c03 tx timeout talking to {MAC}", 1),
        _prio(6, f"device {MAC} connected", 2),
    )


def test_masking_is_the_default_everywhere():
    record = _analyze(_mac_log(), "capture-aa-bb-cc-dd-ee-ff.log")

    everything = json.dumps(record.result) + record.report_markdown
    assert MAC not in everything and MAC.lower() not in everything
    assert record.result["redacted"] is True
    assert "<MAC>" in record.result["entries"][0]["message"]
    assert "<MAC>" in record.result["first_errors"][0]["message"]


def test_redact_false_keeps_addresses_in_text_but_the_file_name_stays_masked():
    record = _analyze(_mac_log(), f"capture {MAC}.log", redact=False)
    result = record.result

    assert result["redacted"] is False
    assert MAC in result["entries"][0]["message"]
    assert MAC in result["first_errors"][0]["message"]
    assert MAC in record.report_markdown
    assert MAC not in result["source"] and "<MAC>" in result["source"]


def test_redact_false_changes_nothing_else():
    masked = _analyze(_sample("dmesg_sample.log"), analysis_id="a" * 32).result
    raw = _analyze(_sample("dmesg_sample.log"), analysis_id="a" * 32, redact=False).result

    notes = [w for w in raw["warnings"] if w["code"] == "unredacted"]
    assert len(notes) == 1 and "NOT masked" in notes[0]["message"]  # the risk is stated
    raw["warnings"] = [w for w in raw["warnings"] if w["code"] != "unredacted"]
    assert {**raw, "redacted": True} == masked  # the sample has no addresses


def test_sources_that_only_differ_by_address_are_added_not_overwritten():
    lines = [f"<6>[    1.000000] {MAC}: one", "<6>[    2.000000] 11:22:33:44:55:66: two"]

    result = _analyze(_log(*lines)).result

    assert sum(result["sources"].values()) == result["total_entries"] == 2


# --- kernel version ------------------------------------------------------------------------------

def _kernel(text):
    return analyze_upload(text.encode(), "k.log", Settings()).result["kernel_version"]


def test_the_kernel_version_comes_from_the_boot_banner_in_every_log_style():
    banner = "Linux version 6.12.1-200.fc41.x86_64 (mockbuild@host) (gcc 14.2.1) #1 SMP"

    assert _kernel(f"[    0.000000] {banner}\n") == "6.12.1-200.fc41.x86_64"
    assert _kernel(f"Dec 29 10:00:01 fedora kernel: [    0.000000] {banner}\n") == "6.12.1-200.fc41.x86_64"
    assert _kernel(f"Dec 29 10:00:01 fedora kernel: {banner}\n") == "6.12.1-200.fc41.x86_64"
    assert _kernel(f"kern  :info  : [    0.000000] {banner}\n") == "6.12.1-200.fc41.x86_64"
    assert _kernel(f'{{"MESSAGE":"{banner}","PRIORITY":"6","SYSLOG_IDENTIFIER":"kernel"}}\n') == "6.12.1-200.fc41.x86_64"


def test_the_kernel_version_does_not_depend_on_how_many_entries_are_kept():
    log = "[    0.000000] Linux version 6.12.1-200.fc41.x86_64 (m@h)\n" + "[    1.0] Bluetooth: hci0: ok\n" * 50

    result = analyze_upload(log.encode(), "k.log", Settings(max_result_entries=5)).result

    assert result["entries_truncated"] and result["kernel_version"] == "6.12.1-200.fc41.x86_64"


@pytest.mark.parametrize("text", [
    "[    1.0] Bluetooth: hci0: ok\n",
    "[    1.0] Bluetooth: the line says Linux version 6.1.0 later in the text\n",
    "[    1.0] Linux version \n",
])
def test_no_banner_means_no_kernel_version(text):
    assert _kernel(text) is None


def test_the_kernel_version_keeps_only_the_version_word():
    result = analyze_upload(
        b"[    0.000000] Linux version 6.12.1-200.fc41.x86_64 (user@buildhost.example) (gcc) #1\n",
        "k.log", Settings()).result

    assert result["kernel_version"] == "6.12.1-200.fc41.x86_64"
    assert "user@buildhost" not in str(result["kernel_version"])
