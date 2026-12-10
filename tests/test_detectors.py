"""Tests for src/detectors.py."""

from pathlib import Path

import pytest

from src.detectors import DEFAULT_RULES, Finding, Rule, detect_failures
from src.parser import parse_line
from src.reader import read_log_file

SAMPLE_DIR = Path(__file__).resolve().parent.parent / "sample_logs"


def _entries(*lines):
    return [parse_line(line) for line in lines]


def _names(findings):
    return [f.rule.name for f in findings]


@pytest.mark.parametrize(
    "line, rule_name",
    [
        ("[ 12.8] Bluetooth: hci0: command 0x0c03 tx timeout", "hci_command_timeout"),
        ("[ 14.9] Bluetooth: hci0: Opcode 0x0c03 failed: -110", "hci_opcode_failed"),
        (
            "[ 4.2] Bluetooth: hci0: Direct firmware load for intel/x.sfi failed with error -2",
            "firmware_load_failure",
        ),
        ("Dec 09 06:43:05 fedora bluetoothd[1]: connect error: Connection refused (111)",
         "connection_refused"),
        ("Dec 09 06:44:02 fedora bluetoothd[1]: Retrying pairing with AA:BB:CC:DD:EE:FF",
         "pairing_problem"),
        ("Dec 09 06:42:10 fedora bluetoothd[1]: Failed to set mode: Failed (0x03)",
         "set_mode_failed"),
        ("[ 5.0] Bluetooth: hci0: rfkill: Bluetooth soft blocked", "rfkill_blocked"),
        ("Dec 09 06:00:00 fedora bluetoothd[1]: No default controller available",
         "no_adapter"),
        ("[ 20.0] Bluetooth: hci0: Retrying controller reset", "controller_reset"),
    ],
)
def test_each_default_rule_detects_its_failure(line, rule_name):
    findings = detect_failures(_entries(line))

    assert rule_name in _names(findings)


def test_healthy_lines_produce_no_findings():
    entries = _entries(
        "[ 3.5] Bluetooth: Core ver 2.22",
        "Dec 09 06:43:40 fedora bluetoothd[1]: Device AA:BB:CC:DD:EE:FF connected",
    )

    assert detect_failures(entries) == []


def test_empty_input_gives_empty_result():
    assert detect_failures([]) == []


def test_finding_counts_and_keeps_all_matching_entries():
    entries = _entries(
        "[ 1.0] Bluetooth: hci0: command 0x0c03 tx timeout",
        "[ 2.0] Bluetooth: Core ver 2.22",
        "[ 3.0] Bluetooth: hci0: command 0x1005 tx timeout",
    )

    (finding,) = detect_failures(entries)

    assert isinstance(finding, Finding)
    assert finding.count == 2
    assert finding.first.timestamp == "1.0"
    assert [e.timestamp for e in finding.entries] == ["1.0", "3.0"]


def test_one_entry_can_match_several_rules():
    entries = _entries("[ 4.2] Bluetooth: hci0: firmware failed, retrying controller reset")

    assert {"firmware_load_failure", "controller_reset"} <= set(_names(detect_failures(entries)))


def test_matching_is_case_insensitive():
    findings = detect_failures(_entries("[ 1.0] Bluetooth: HCI0: COMMAND 0X0C03 TX TIMEOUT"))

    assert _names(findings) == ["hci_command_timeout"]


def test_accepts_a_generator():
    gen = (e for e in _entries("[ 1.0] Bluetooth: hci0: command 0x0c03 tx timeout"))

    assert _names(detect_failures(gen)) == ["hci_command_timeout"]


def test_custom_rules_replace_the_defaults():
    import re

    custom = Rule("demo", "Demo", re.compile("hello"), "say hi")
    entries = _entries(
        "[ 1.0] Bluetooth: hello world",
        "[ 2.0] Bluetooth: hci0: command 0x0c03 tx timeout",
    )

    assert _names(detect_failures(entries, rules=[custom])) == ["demo"]


def test_default_rules_are_well_formed():
    names = [rule.name for rule in DEFAULT_RULES]

    assert len(names) == len(set(names)), "rule names must be unique"
    assert all(rule.title and rule.advice for rule in DEFAULT_RULES)


def test_findings_follow_rule_order():
    entries = _entries(
        "[ 1.0] Bluetooth: hci0: Retrying controller reset",
        "[ 2.0] Bluetooth: hci0: command 0x0c03 tx timeout",
    )
    order = [rule.name for rule in DEFAULT_RULES]

    names = _names(detect_failures(entries))

    assert names == sorted(names, key=order.index)


def test_dmesg_sample_log_findings():
    findings = detect_failures(read_log_file(SAMPLE_DIR / "dmesg_sample.log"))

    assert _names(findings) == [
        "hci_command_timeout",
        "hci_opcode_failed",
        "firmware_load_failure",
        "controller_reset",
    ]
    assert findings[-1].count == 2  # "Retrying controller reset" and "... complete"


def test_journal_sample_log_findings():
    findings = detect_failures(read_log_file(SAMPLE_DIR / "journal_sample.log"))

    assert _names(findings) == [
        "connection_refused",
        "pairing_problem",
        "set_mode_failed",
    ]
