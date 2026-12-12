"""Tests for src/privacy.py and src/stats.py."""

from pathlib import Path

import pytest

from src.parser import Severity, parse_line
from src.privacy import MAC_PLACEHOLDER, redact_macs
from src.reader import read_log_file
from src.stats import UNKNOWN_SOURCE, normalize_message, summarize

SAMPLE_DIR = Path(__file__).resolve().parent.parent / "sample_logs"


def _entries(*lines):
    return [parse_line(line) for line in lines]


# --- privacy ---------------------------------------------------------------

@pytest.mark.parametrize(
    "text, expected",
    [
        ("Device AA:BB:CC:DD:EE:FF connected", f"Device {MAC_PLACEHOLDER} connected"),
        ("aa-bb-cc-dd-ee-ff paired", f"{MAC_PLACEHOLDER} paired"),
        ("two 11:22:33:44:55:66 and 77:88:99:AA:BB:CC", f"two {MAC_PLACEHOLDER} and {MAC_PLACEHOLDER}"),
        ("no address here", "no address here"),
        ("too short AA:BB:CC:DD:EE", "too short AA:BB:CC:DD:EE"),
        # an underscore or other non-hex character next to the address (was a leak)
        ("Failed to connect dev_11:22:33:44:55:66", f"Failed to connect dev_{MAC_PLACEHOLDER}"),
        ("capture_AA:BB:CC:DD:EE:FF.log", f"capture_{MAC_PLACEHOLDER}.log"),
        ("addr=AA:BB:CC:DD:EE:FF,type=1", f"addr={MAC_PLACEHOLDER},type=1"),
        ("(AA:BB:CC:DD:EE:FF)", f"({MAC_PLACEHOLDER})"),
        ("[AA-BB-CC-DD-EE-FF]", f"[{MAC_PLACEHOLDER}]"),
        ("MAC:AA:BB:CC:DD:EE:FF", f"MAC:{MAC_PLACEHOLDER}"),
        ("name_aa:bb:cc:dd:ee:ff_end", f"name_{MAC_PLACEHOLDER}_end"),
        # whole octets only, and dates are not addresses
        ("capture-2026-12-12-18-54-30.log", "capture-2026-12-12-18-54-30.log"),
        ("0123AA:BB:CC:DD:EE:FF", "0123AA:BB:CC:DD:EE:FF"),
        ("uuid e6f6c7d4-5b2f-4f5e-9a1c-0a1b2c3d4e5f", "uuid e6f6c7d4-5b2f-4f5e-9a1c-0a1b2c3d4e5f"),
    ],
)
def test_redact_macs(text, expected):
    assert redact_macs(text) == expected


def test_redact_macs_custom_placeholder():
    assert redact_macs("x AA:BB:CC:DD:EE:FF", placeholder="***") == "x ***"


# --- normalize_message -----------------------------------------------------

def test_normalize_groups_changing_numbers():
    a = normalize_message("hci0: command 0x0c03 tx timeout")
    b = normalize_message("hci0: command 0x1005 tx timeout")

    assert a == b == "hci0: command <HEX> tx timeout"


def test_normalize_keeps_digits_inside_words_and_masks_standalone_numbers():
    assert normalize_message("hci0: failed with error -2") == "hci0: failed with error -<N>"


def test_normalize_masks_mac_addresses():
    assert normalize_message("Retrying pairing with AA:BB:CC:DD:EE:FF") == (
        f"Retrying pairing with {MAC_PLACEHOLDER}"
    )


# --- summarize -------------------------------------------------------------

def test_summary_of_nothing():
    summary = summarize([])

    assert summary.total == 0
    assert summary.by_severity == {Severity.ERROR: 0, Severity.WARNING: 0, Severity.INFO: 0}
    assert summary.by_source == {}
    assert summary.top_problems == []
    assert summary.first_timestamp is None
    assert summary.last_timestamp is None


def test_severity_and_source_counts():
    summary = summarize(
        _entries(
            "[ 1.0] Bluetooth: hci0: command 0x0c03 tx timeout",
            "[ 2.0] Bluetooth: hci0: Warning: old firmware",
            "[ 3.0] Bluetooth: Core ver 2.22",
            "Dec 09 06:00:00 fedora bluetoothd[1]: Started",
            "no known format",
        )
    )

    assert summary.total == 5
    assert summary.by_severity == {
        Severity.ERROR: 1,
        Severity.WARNING: 1,
        Severity.INFO: 3,
    }
    assert summary.by_source == {"Bluetooth": 3, "bluetoothd": 1, UNKNOWN_SOURCE: 1}
    assert list(summary.by_source)[0] == "Bluetooth"  # most common first


def test_timestamps_use_first_and_last_that_exist():
    summary = summarize(
        _entries("no known format", "[ 1.0] Bluetooth: a", "[ 9.5] Bluetooth: b", "also unknown")
    )

    assert summary.first_timestamp == "1.0"
    assert summary.last_timestamp == "9.5"


def test_repeated_problems_are_grouped_and_ranked():
    summary = summarize(
        _entries(
            "[ 1.0] Bluetooth: hci0: command 0x0c03 tx timeout",
            "[ 2.0] Bluetooth: hci0: command 0x1005 tx timeout",
            "[ 3.0] Bluetooth: hci0: command 0x2001 tx timeout",
            "[ 4.0] Bluetooth: hci0: Warning: old firmware",
            "[ 5.0] Bluetooth: Core ver 2.22",
        )
    )

    top = summary.top_problems
    assert [(p.message, p.severity, p.count) for p in top] == [
        ("hci0: command <HEX> tx timeout", Severity.ERROR, 3),
        ("hci0: Warning: old firmware", Severity.WARNING, 1),
    ]


def test_info_messages_are_not_listed_as_problems():
    summary = summarize(_entries("[ 1.0] Bluetooth: Core ver 2.22"))

    assert summary.top_problems == []


def test_top_n_limits_and_zero_keeps_none():
    entries = _entries(
        "[ 1.0] Bluetooth: error one",
        "[ 2.0] Bluetooth: error two",
        "[ 3.0] Bluetooth: error three",
    )

    assert len(summarize(entries, top_n=2).top_problems) == 2
    assert summarize(entries, top_n=0).top_problems == []


def test_negative_top_n_is_rejected():
    with pytest.raises(ValueError):
        summarize([], top_n=-1)


def test_ties_are_ordered_by_message_for_stable_output():
    entries = _entries("[ 1.0] Bluetooth: zebra error", "[ 2.0] Bluetooth: alpha error")

    messages = [p.message for p in summarize(entries).top_problems]

    assert messages == ["alpha error", "zebra error"]


def test_accepts_a_generator():
    gen = (e for e in _entries("[ 1.0] Bluetooth: error"))

    assert summarize(gen).total == 1


def test_dmesg_sample_summary():
    summary = summarize(read_log_file(SAMPLE_DIR / "dmesg_sample.log"))

    assert summary.total == 12
    assert summary.by_severity[Severity.ERROR] == 3
    assert summary.by_severity[Severity.WARNING] == 2
    assert summary.first_timestamp == "3.512345"
    assert summary.last_timestamp == "25.000001"


def test_journal_sample_summary_has_no_mac_addresses_in_problems():
    summary = summarize(read_log_file(SAMPLE_DIR / "journal_sample.log"))

    assert all("AA:BB" not in p.message for p in summary.top_problems)
    assert summary.by_source[UNKNOWN_SOURCE] == 1
