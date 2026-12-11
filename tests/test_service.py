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
    assert result["source"] == {
        "filename": "dmesg_sample.log",
        "size_bytes": len(_sample("dmesg_sample.log")),
        "unrecognised_lines": 0,
        "truncated_lines": 0,
    }
    assert result["summary"]["total_entries"] == 12
    assert result["summary"]["severity_counts"] == {"ERROR": 3, "WARNING": 2, "INFO": 7}
    assert result["summary"]["time_span"] == {"first": "3.512345", "last": "25.000001"}
    assert result["summary"]["finding_count"] == 4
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

    assert result["summary"]["severity_counts"] == {"ERROR": 2, "WARNING": 1, "INFO": 4}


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

    assert record.result["summary"]["total_entries"] == 1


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

    assert result["summary"]["total_entries"] == 21
    assert [w["code"] for w in result["warnings"]] == ["invalid_utf8"]


def test_utf8_bom_is_ignored():
    data = b"\xef\xbb\xbf[ 1.0] Bluetooth: Core ver 2.22\n"

    result = _analyze(data).result

    assert result["summary"]["time_span"]["first"] == "1.0"
    assert result["source"]["unrecognised_lines"] == 0


def test_upload_with_only_blank_and_whitespace_after_validation_is_empty():
    with pytest.raises(UploadError) as info:
        _analyze(b"   \xc2\xa0   \n")  # spaces and a non-breaking space

    assert info.value.code == CODE_EMPTY_FILE


def test_windows_and_old_mac_line_endings():
    data = b"[ 1.0] Bluetooth: a\r\n[ 2.0] Bluetooth: b\r[ 3.0] Bluetooth: c\n"

    assert _analyze(data).result["summary"]["total_entries"] == 3


# --- long lines, odd content ----------------------------------------------

def test_overlong_lines_are_truncated_with_a_warning():
    data = b"[ 1.0] Bluetooth: " + b"x" * 500 + b"\n[ 2.0] Bluetooth: short\n"

    result = _analyze(data, settings=Settings(max_line_length=128)).result

    assert result["source"]["truncated_lines"] == 1
    assert result["summary"]["total_entries"] == 2
    warning = result["warnings"][0]
    assert warning["code"] == "truncated_lines"
    assert warning["count"] == 1


def test_unrecognised_lines_are_counted_and_warned_about():
    data = b"[ 1.0] Bluetooth: ok\nthis is not a log line\nneither is this\n"

    result = _analyze(data).result

    assert result["source"]["unrecognised_lines"] == 2
    assert result["warnings"] == [{
        "code": "unrecognised_lines",
        "message": "2 line(s) were not in a recognised log format and were analysed as plain text.",
        "count": 2,
    }]


def test_content_with_no_log_lines_at_all_is_still_analysed_as_text():
    result = _analyze(b"just some words\n").result

    assert result["summary"]["total_entries"] == 1
    assert result["source"]["unrecognised_lines"] == 1


def test_html_or_script_content_is_kept_as_inert_text():
    data = b"<script>alert(1)</script>\n[ 1.0] Bluetooth: ok\n"

    result = _analyze(data).result

    assert result["summary"]["total_entries"] == 2  # analysed as text, never executed
    assert json.loads(json.dumps(result)) == result


# --- privacy ---------------------------------------------------------------

def test_mac_addresses_never_appear_in_result_or_report():
    record = _analyze(_sample("journal_sample.log"), "journal_sample.log")

    combined = json.dumps(record.result) + record.report_markdown
    assert not re.search(r"(?i)\b(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}\b", combined)
    assert "<MAC>" in combined


def test_mac_addresses_in_the_file_name_are_masked():
    record = _analyze(_sample("dmesg_sample.log"), "capture AA:BB:CC:DD:EE:FF.log")

    assert record.result["source"]["filename"] == "capture <MAC>.log"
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
