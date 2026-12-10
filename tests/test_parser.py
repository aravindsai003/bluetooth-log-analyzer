"""Tests for src/parser.py."""

from pathlib import Path

import pytest

from src.parser import Severity, detect_severity, parse_line, parse_lines

SAMPLE_DIR = Path(__file__).resolve().parent.parent / "sample_logs"


# --- parse_line: formats ---------------------------------------------------

def test_parse_dmesg_line():
    entry = parse_line("[   12.883301] Bluetooth: hci0: command 0x0c03 tx timeout")

    assert entry.timestamp == "12.883301"
    assert entry.source == "Bluetooth"
    assert entry.message == "hci0: command 0x0c03 tx timeout"
    assert entry.host is None
    assert entry.severity is Severity.ERROR


def test_parse_dmesg_human_timestamp():
    entry = parse_line("[Tue Dec  9 06:40:01 2026] Bluetooth: Core ver 2.22")

    assert entry.timestamp == "Tue Dec  9 06:40:01 2026"
    assert entry.source == "Bluetooth"
    assert entry.message == "Core ver 2.22"
    assert entry.severity is Severity.INFO


def test_parse_journal_short_line_with_pid():
    entry = parse_line("Dec 09 06:42:10 fedora bluetoothd[1234]: Failed to set mode")

    assert entry.timestamp == "Dec 09 06:42:10"
    assert entry.host == "fedora"
    assert entry.source == "bluetoothd"
    assert entry.message == "Failed to set mode"
    assert entry.severity is Severity.ERROR


def test_parse_journal_line_without_pid():
    entry = parse_line("Dec 09 06:40:01 fedora kernel: Bluetooth: Core ver 2.22")

    assert entry.source == "kernel"
    assert entry.message == "Bluetooth: Core ver 2.22"


def test_parse_journal_iso_line():
    entry = parse_line(
        "2026-12-09T06:42:10+0530 fedora bluetoothd[1234]: Battery Provider is deprecated"
    )

    assert entry.timestamp == "2026-12-09T06:42:10+0530"
    assert entry.host == "fedora"
    assert entry.source == "bluetoothd"
    assert entry.severity is Severity.WARNING


# --- parse_line: edge cases ------------------------------------------------

@pytest.mark.parametrize("blank", ["", "   ", "\n", "\t\r\n"])
def test_blank_line_returns_none(blank):
    assert parse_line(blank) is None


def test_unrecognised_line_is_kept():
    entry = parse_line("this line is in no known format\n")

    assert entry is not None
    assert entry.timestamp is None
    assert entry.source is None
    assert entry.message == "this line is in no known format"
    assert entry.raw == "this line is in no known format"


def test_raw_line_is_preserved_without_newline():
    line = "[    1.000000] Bluetooth: Core ver 2.22"

    assert parse_line(line + "\n").raw == line


# --- detect_severity -------------------------------------------------------

@pytest.mark.parametrize(
    "message, expected",
    [
        ("Opcode 0x0c03 failed: -110", Severity.ERROR),
        ("command 0x0c03 tx timeout", Severity.ERROR),
        ("connect error: Connection refused (111)", Severity.ERROR),
        ("Warning: firmware version is older than expected", Severity.WARNING),
        ("Retrying controller reset", Severity.WARNING),
        ("Battery Provider Manager is deprecated", Severity.WARNING),
        ("Bluetooth daemon 5.79", Severity.INFO),
        ("Device connected", Severity.INFO),
    ],
)
def test_detect_severity(message, expected):
    assert detect_severity(message) is expected


def test_error_beats_warning_when_both_present():
    assert detect_severity("Warning: retry failed") is Severity.ERROR


def test_severity_uses_whole_words_only():
    # "terror" and "warned" contain keywords as substrings but are not matches.
    assert detect_severity("terror of the deep") is Severity.INFO


# --- parse_lines and the sample logs ---------------------------------------

def test_parse_lines_skips_blank_lines():
    entries = list(parse_lines(["", "[ 1.0] Bluetooth: a", "  ", "[ 2.0] Bluetooth: b"]))

    assert [e.message for e in entries] == ["a", "b"]


def test_dmesg_sample_log():
    lines = (SAMPLE_DIR / "dmesg_sample.log").read_text().splitlines()
    entries = list(parse_lines(lines))

    assert len(entries) == sum(1 for line in lines if line.strip())
    assert all(e.timestamp is not None for e in entries)
    severities = {e.severity for e in entries}
    assert severities == {Severity.ERROR, Severity.WARNING, Severity.INFO}


def test_journal_sample_log():
    lines = (SAMPLE_DIR / "journal_sample.log").read_text().splitlines()
    entries = list(parse_lines(lines))

    assert len(entries) == len(lines)
    # Exactly one line, the last, is in an unknown format.
    assert [e.timestamp is None for e in entries].count(True) == 1
    assert entries[-1].timestamp is None
    errors = [e for e in entries if e.severity is Severity.ERROR]
    assert len(errors) == 2
