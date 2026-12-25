"""Tests for rule categories/severities and configurable rules."""

import json
import re

import pytest

from src.analyzer import EXIT_ERROR, EXIT_FINDINGS, EXIT_OK, analyze_entries, main
from src.detectors import (
    DEFAULT_RULES,
    MAX_PATTERN_LENGTH,
    MAX_RULES,
    Finding,
    Rule,
    RuleConfigError,
    detect_failures,
    load_rules_file,
    rules_from_dicts,
    rules_to_dicts,
)
from src.parser import Severity, parse_line


def _entry(message):
    return parse_line(f"[ 1.0] Bluetooth: {message}")


def _valid(**overrides):
    item = {"name": "demo", "title": "Demo", "pattern": "hello"}
    item.update(overrides)
    return item


# --- built-in rule metadata ------------------------------------------------

def test_every_default_rule_has_category_and_severity():
    for rule in DEFAULT_RULES:
        assert rule.category and rule.category != "general", rule.name
        assert isinstance(rule.severity, Severity)
        assert rule.severity in (Severity.ERROR, Severity.WARNING)


def test_default_categories():
    categories = {rule.name: rule.category for rule in DEFAULT_RULES}

    assert categories == {
        "hci_command_timeout": "hci",
        "hci_opcode_failed": "hci",
        "firmware_load_failure": "firmware",
        "connection_refused": "connection",
        "pairing_problem": "pairing",
        "set_mode_failed": "adapter",
        "rfkill_blocked": "adapter",
        "no_adapter": "adapter",
        "controller_reset": "controller",
        "controller_not_accepting_commands": "controller",
        "hci_frame_reassembly_failed": "hci",
        "hci_link_tx_timeout": "hci",
        "hci_unexpected_event": "hci",
        "usb_transport_error": "adapter",
        "acl_unknown_handle": "connection",
        "profile_connect_failed": "connection",
        "l2cap_data_error": "connection",
        "controller_reset_failed": "controller",
        "vendor_command_failed": "controller",
        "soc_setup_failed": "controller",
        "page_timeout": "connection",
        "vendor_setup_failed": "controller",
        "hci_malformed_data": "hci",
        "scan_or_advertising_failed": "adapter",
    }


# The web frontend has friendly names for exactly these categories (others are
# shown prettified, which works but reads worse). Keep built-in rules inside it.
FRONTEND_KNOWN_CATEGORIES = {
    "hci", "firmware", "connection", "pairing", "adapter", "controller", "general",
}


def test_builtin_categories_are_ones_the_frontend_has_labels_for():
    assert {rule.category for rule in DEFAULT_RULES} <= FRONTEND_KNOWN_CATEGORIES


def test_old_style_rule_construction_still_works_with_defaults():
    rule = Rule("demo", "Demo", re.compile("x"), "advice")

    assert rule.category == "general"
    assert rule.severity is Severity.ERROR


def test_finding_first_and_last():
    entries = [_entry("command 0x0c03 tx timeout"), _entry("hello"),
               _entry("command 0x1005 tx timeout")]

    (finding,) = detect_failures(entries)

    assert isinstance(finding, Finding)
    assert finding.first is entries[0]
    assert finding.last is entries[2]


def test_finding_last_equals_first_for_a_single_match():
    (finding,) = detect_failures([_entry("command 0x0c03 tx timeout")])

    assert finding.first is finding.last


# --- rules_from_dicts ------------------------------------------------------

def test_valid_rule_is_built_with_defaults():
    (rule,) = rules_from_dicts([_valid()])

    assert rule == Rule("demo", "Demo", re.compile("hello", re.IGNORECASE), "",
                        "general", Severity.ERROR)


def test_all_fields_are_used():
    (rule,) = rules_from_dicts(
        [_valid(advice="do x", category="my-area", severity="warning")]
    )

    assert rule.advice == "do x"
    assert rule.category == "my-area"
    assert rule.severity is Severity.WARNING


def test_patterns_are_case_insensitive():
    (rule,) = rules_from_dicts([_valid(pattern="hello")])

    assert rule.pattern.search("HELLO there")


@pytest.mark.parametrize(
    "items, message",
    [
        ("not a list", "must be a list"),
        ([], "empty"),
        ([123], "must be an object"),
        ([{"title": "T", "pattern": "p"}], "missing required field 'name'"),
        ([_valid(title="")], "must not be empty"),
        ([_valid(pattern="   ")], "must not be empty"),
        ([_valid(title=5)], "must be a string"),
        ([_valid(extra="x")], "unknown field"),
        ([_valid(name="Bad Name")], "name must be lowercase"),
        ([_valid(name="1abc")], "name must be lowercase"),
        ([_valid(name="demo\n")], "name must be lowercase"),
        ([_valid(category="hci\n")], "category must be"),
        ([_valid(pattern="(unclosed")], "invalid regular expression"),
        ([_valid(category="Has Space")], "category must be"),
        ([_valid(severity="fatal")], "severity must be"),
        ([_valid(pattern="x" * (MAX_PATTERN_LENGTH + 1))], "longer than"),
        ([_valid(), _valid()], "duplicate"),
        ([_valid(name=f"r{i}") for i in range(MAX_RULES + 1)], "too many rules"),
    ],
)
def test_invalid_definitions_are_rejected_with_a_clear_message(items, message):
    with pytest.raises(RuleConfigError, match=message):
        rules_from_dicts(items)


def test_error_message_names_the_offending_rule():
    with pytest.raises(RuleConfigError, match="rule 'demo'"):
        rules_from_dicts([_valid(severity="nope")])


def test_default_rules_survive_a_round_trip():
    assert rules_from_dicts(rules_to_dicts(DEFAULT_RULES)) == list(DEFAULT_RULES)


# --- load_rules_file -------------------------------------------------------

def test_load_rules_file_accepts_a_wrapped_object(tmp_path):
    path = tmp_path / "rules.json"
    path.write_text(json.dumps({"rules": [_valid()]}))

    assert [r.name for r in load_rules_file(path)] == ["demo"]


def test_load_rules_file_accepts_a_bare_list(tmp_path):
    path = tmp_path / "rules.json"
    path.write_text(json.dumps([_valid()]))

    assert [r.name for r in load_rules_file(str(path))] == ["demo"]


@pytest.mark.parametrize(
    "content, message",
    [
        ("{not json", "not valid JSON"),
        (json.dumps({"rules": [_valid()], "extra": 1}), "only the key 'rules'"),
        (json.dumps({"rules": []}), "empty"),
        (json.dumps("text"), "must be a list"),
    ],
)
def test_bad_rules_files(tmp_path, content, message):
    path = tmp_path / "rules.json"
    path.write_text(content)

    with pytest.raises(RuleConfigError, match=message):
        load_rules_file(path)


def test_missing_rules_file(tmp_path):
    with pytest.raises(RuleConfigError, match="not found"):
        load_rules_file(tmp_path / "nope.json")


def test_rules_path_that_is_a_directory(tmp_path):
    with pytest.raises(RuleConfigError, match="Cannot read"):
        load_rules_file(tmp_path)


def test_rules_file_with_invalid_utf8(tmp_path):
    path = tmp_path / "rules.json"
    path.write_bytes(b"\xff\xfe\x00bad")

    with pytest.raises(RuleConfigError):
        load_rules_file(path)


# --- using custom rules ----------------------------------------------------

def test_analyze_entries_uses_custom_rules():
    rules = rules_from_dicts([_valid(pattern="tx timeout", category="mine")])

    result = analyze_entries([_entry("command 0x0c03 tx timeout")], rules=rules)

    assert [(f.rule.name, f.rule.category) for f in result.findings] == [("demo", "mine")]


# --- command line ----------------------------------------------------------

def test_dump_rules_prints_loadable_json(capsys, tmp_path):
    assert main(["--dump-rules"]) == EXIT_OK
    dumped = capsys.readouterr().out
    path = tmp_path / "dumped.json"
    path.write_text(dumped)

    assert load_rules_file(path) == list(DEFAULT_RULES)


def test_dump_rules_needs_no_log_source(capsys):
    assert main(["--dump-rules"]) == EXIT_OK
    capsys.readouterr()


def test_cli_rules_option_replaces_default_rules(tmp_path, capsys):
    rules = tmp_path / "rules.json"
    rules.write_text(json.dumps([_valid(pattern="tx timeout", title="My rule")]))
    log = tmp_path / "bt.log"
    log.write_text("[ 1.0] Bluetooth: hci0: command 0x0c03 tx timeout\n"
                   "[ 2.0] Bluetooth: hci0: Retrying controller reset\n")

    code = main([str(log), "--rules", str(rules), "--fail-on-findings"])
    out = capsys.readouterr().out

    assert code == EXIT_FINDINGS
    assert "My rule" in out
    assert "Controller reset" not in out  # default rules were replaced


def test_cli_bad_rules_file_gives_exit_2(tmp_path, capsys):
    log = tmp_path / "bt.log"
    log.write_text("[ 1.0] Bluetooth: x\n")
    rules = tmp_path / "rules.json"
    rules.write_text("{broken")

    code = main([str(log), "--rules", str(rules)])
    captured = capsys.readouterr()

    assert code == EXIT_ERROR
    assert captured.err.startswith("error: Rules file")
    assert captured.out == ""


# --- reports show category and severity ------------------------------------

def test_markdown_report_shows_category_and_severity(tmp_path, capsys):
    log = tmp_path / "bt.log"
    log.write_text("[ 1.0] Bluetooth: hci0: Retrying controller reset\n")

    main([str(log)])
    out = capsys.readouterr().out

    assert "- **Category:** `controller`" in out
    assert "- **Severity:** WARNING" in out


def test_json_report_shows_category_and_severity(tmp_path, capsys):
    log = tmp_path / "bt.log"
    log.write_text("[ 1.0] Bluetooth: hci0: command 0x0c03 tx timeout\n")

    main([str(log), "--format", "json"])
    finding = json.loads(capsys.readouterr().out)["findings"][0]

    assert finding["category"] == "hci"
    assert finding["severity"] == "ERROR"
