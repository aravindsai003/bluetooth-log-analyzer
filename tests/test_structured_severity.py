"""Tests for structured (real priority) severity in src/parser.py."""

import json
from pathlib import Path

import pytest

from src.detectors import detect_failures
from src.parser import Severity, parse_line, severity_from_level
from src.reader import read_log_file
from src.stats import summarize

SAMPLE_DIR = Path(__file__).resolve().parent.parent / "sample_logs"


def _json_line(**fields):
    base = {"MESSAGE": "hello", "SYSLOG_IDENTIFIER": "bluetoothd"}
    base.update(fields)
    return json.dumps(base)


# --- level mapping ---------------------------------------------------------

@pytest.mark.parametrize(
    "level, expected",
    [
        (0, Severity.ERROR),    # emerg
        (1, Severity.ERROR),    # alert
        (2, Severity.ERROR),    # crit
        (3, Severity.ERROR),    # err
        (4, Severity.WARNING),  # warn
        (5, Severity.INFO),     # notice
        (6, Severity.INFO),     # info
        (7, Severity.INFO),     # debug
    ],
)
def test_severity_from_level(level, expected):
    assert severity_from_level(level) is expected


# --- dmesg -r (raw "<N>") --------------------------------------------------

def test_raw_priority_decides_severity_without_keywords():
    entry = parse_line("<3>[   12.883301] Bluetooth: hci0: all quiet")

    assert entry.severity is Severity.ERROR
    assert entry.timestamp == "12.883301"
    assert entry.source == "Bluetooth"
    assert entry.message == "hci0: all quiet"


def test_raw_priority_beats_misleading_keywords():
    entry = parse_line("<6>[ 1.0] Bluetooth: 0 errors, timeout counter reset")

    assert entry.severity is Severity.INFO


@pytest.mark.parametrize(
    "pri, expected",
    [("<4>", Severity.WARNING), ("<30>", Severity.INFO), ("<27>", Severity.ERROR)],
)
def test_raw_priority_uses_only_the_level_bits(pri, expected):
    # 30 = facility 3 * 8 + level 6 (info); 27 = facility 3 * 8 + level 3 (err)
    assert parse_line(f"{pri}[ 1.0] Bluetooth: x").severity is expected


# --- dmesg -x (decoded "kern  :err   :") -----------------------------------

def test_decoded_priority_line():
    entry = parse_line("kern  :err   : [   12.883301] Bluetooth: hci0: hello")

    assert entry.severity is Severity.ERROR
    assert entry.timestamp == "12.883301"
    assert entry.source == "Bluetooth"
    assert entry.message == "hci0: hello"


@pytest.mark.parametrize(
    "level, expected",
    [
        ("emerg", Severity.ERROR),
        ("alert", Severity.ERROR),
        ("crit", Severity.ERROR),
        ("err", Severity.ERROR),
        ("warn", Severity.WARNING),
        ("notice", Severity.INFO),
        ("info", Severity.INFO),
        ("debug", Severity.INFO),
    ],
)
def test_decoded_levels(level, expected):
    line = f"kern  :{level:<6}: [ 1.0] Bluetooth: hello"

    assert parse_line(line).severity is expected


def test_decoded_priority_with_human_timestamp():
    entry = parse_line("kern  :warn  : [Tue Dec  9 06:40:01 2026] Bluetooth: hello")

    assert entry.severity is Severity.WARNING
    assert entry.timestamp == "Tue Dec  9 06:40:01 2026"


def test_priority_prefix_on_unrecognised_line_still_sets_severity():
    entry = parse_line("<3>some odd line")

    assert entry.severity is Severity.ERROR
    assert entry.timestamp is None
    assert entry.message == "some odd line"


def test_ordinary_text_that_resembles_a_decoded_prefix_is_not_misread():
    entry = parse_line("Dec 09 06:40:01 fedora bluetoothd[1]: kern: info: nothing to see")

    assert entry.source == "bluetoothd"
    assert entry.message == "kern: info: nothing to see"


# --- journalctl -o json ----------------------------------------------------

def test_journal_json_entry_fields():
    entry = parse_line(
        _json_line(
            PRIORITY="3",
            MESSAGE="Failed to set mode",
            _HOSTNAME="fedora",
            __REALTIME_TIMESTAMP="1765329600000000",
        )
    )

    assert entry.severity is Severity.ERROR
    assert entry.message == "Failed to set mode"
    assert entry.source == "bluetoothd"
    assert entry.host == "fedora"
    assert entry.timestamp == "2025-12-10T01:20:00+0000"


@pytest.mark.parametrize(
    "priority, expected",
    [("0", Severity.ERROR), ("3", Severity.ERROR), ("4", Severity.WARNING),
     ("5", Severity.INFO), ("7", Severity.INFO)],
)
def test_journal_json_priorities(priority, expected):
    assert parse_line(_json_line(PRIORITY=priority)).severity is expected


def test_journal_json_priority_beats_keywords():
    entry = parse_line(_json_line(PRIORITY="6", MESSAGE="connection failed (handled)"))

    assert entry.severity is Severity.INFO


@pytest.mark.parametrize("bad", [None, "", "x", "9", "-1", "3.5"])
def test_journal_json_bad_or_missing_priority_falls_back_to_keywords(bad):
    fields = {"MESSAGE": "operation failed"}
    if bad is not None:
        fields["PRIORITY"] = bad

    assert parse_line(json.dumps(fields)).severity is Severity.ERROR
    assert parse_line(json.dumps({**fields, "MESSAGE": "all good"})).severity is Severity.INFO


def test_journal_json_binary_message_is_decoded_with_replacement():
    entry = parse_line(_json_line(MESSAGE=[111, 107, 32, 255]))

    assert entry.message == "ok �"


def test_journal_json_unusable_binary_message_becomes_empty():
    entry = parse_line(_json_line(MESSAGE=[1, 2, "x"]))

    assert entry is not None
    assert entry.message == ""


def test_journal_json_source_falls_back_to_comm():
    line = json.dumps({"MESSAGE": "x", "_COMM": "kworker"})

    assert parse_line(line).source == "kworker"


def test_journal_json_missing_timestamp_and_host():
    entry = parse_line(json.dumps({"MESSAGE": "x"}))

    assert entry.timestamp is None
    assert entry.host is None
    assert entry.source is None


def test_journal_json_bad_timestamp_is_ignored():
    assert parse_line(_json_line(__REALTIME_TIMESTAMP="not-a-number")).timestamp is None
    assert parse_line(_json_line(__REALTIME_TIMESTAMP="9" * 30)).timestamp is None


@pytest.mark.parametrize(
    "line",
    ['{"not": "journald"}', "{broken json", "[1, 2, 3]", '{"MESSAGE"', "{}"],
)
def test_non_journal_json_lines_are_kept_as_unknown(line):
    entry = parse_line(line)

    assert entry is not None
    assert entry.timestamp is None
    assert entry.source is None
    assert entry.message == line


# --- sample logs -----------------------------------------------------------

def test_decoded_dmesg_sample():
    entries = read_log_file(SAMPLE_DIR / "dmesg_decoded_sample.log")
    summary = summarize(entries)

    assert summary.total == 9
    assert summary.by_severity == {
        Severity.ERROR: 3,
        Severity.WARNING: 1,
        Severity.INFO: 5,
    }
    # "Retrying controller reset" is level notice, so it is INFO, although
    # the keyword fallback alone would have called it a WARNING.
    retry = next(e for e in entries if "Retrying" in e.message)
    assert retry.severity is Severity.INFO
    assert [f.rule.name for f in detect_failures(entries)] == [
        "hci_command_timeout",
        "hci_opcode_failed",
        "firmware_load_failure",
        "controller_reset",
    ]


def test_journal_json_sample():
    entries = read_log_file(SAMPLE_DIR / "journal_json_sample.log")
    summary = summarize(entries)

    assert summary.total == 7
    assert summary.by_severity == {
        Severity.ERROR: 2,
        Severity.WARNING: 1,
        Severity.INFO: 4,
    }
    assert summary.by_source == {"bluetoothd": 7}
    assert entries[0].timestamp == "2025-12-10T01:20:00+0000"
    assert entries[-1].message == "ok �"
    assert [f.rule.name for f in detect_failures(entries)] == [
        "connection_refused",
        "pairing_problem",
        "set_mode_failed",
    ]
