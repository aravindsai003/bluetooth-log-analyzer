"""Keeps docs/api-contract.md and the code in agreement.

If one of these tests fails, either the code changed (update the document and
tell the web developer) or the document was edited by hand (fix it). See
tests/contract_examples.py for how to regenerate the examples.
"""

import json
import re
from pathlib import Path

import pytest

from src import config as config_module
from src.config import Settings
from src.contract import (
    ANALYZE_PATH,
    API_VERSION,
    ERROR_STATUS,
    HEALTH_PATH,
    REPORT_PATH,
    RESULT_PATH,
    error_body,
    health_body,
    parse_redact,
)
from src.detectors import DEFAULT_RULES
from src.service import (
    CODE_EMPTY_FILE,
    CODE_FILE_TOO_LARGE,
    CODE_NOT_TEXT,
    SCHEMA_VERSION,
)
from tests.contract_examples import (
    DOC_PATH,
    example_objects,
    render_examples,
    rules_table,
)

DOC = DOC_PATH.read_text(encoding="utf-8")
EXAMPLE_RE = re.compile(r"<!-- example:([a-z-]+) -->\n```json\n(.*?)\n```", re.DOTALL)
DOCUMENTED = {name: text for name, text in EXAMPLE_RE.findall(DOC)}


# --- examples are real ------------------------------------------------------

def test_every_example_is_present_exactly_once():
    names = [name for name, _ in EXAMPLE_RE.findall(DOC)]

    assert sorted(names) == sorted(example_objects())
    assert len(names) == len(set(names))


@pytest.mark.parametrize("name", sorted(example_objects()))
def test_documented_example_matches_the_real_output(name):
    assert json.loads(DOCUMENTED[name]) == example_objects()[name]


@pytest.mark.parametrize("name", sorted(example_objects()))
def test_documented_example_text_is_exactly_what_the_generator_prints(name):
    assert DOCUMENTED[name] == render_examples()[name]


def test_analyze_example_is_a_genuine_analysis_of_the_sample_log():
    result = json.loads(DOCUMENTED["analyze-response"])

    assert result["source"] == "dmesg_sample.log"
    assert result["total_entries"] == 12
    assert [f["rule"] for f in result["findings"]] == [
        "hci_command_timeout", "hci_opcode_failed", "firmware_load_failure", "controller_reset",
    ]


# --- tables and names -------------------------------------------------------

def test_rules_table_is_current():
    assert rules_table() in DOC


def test_error_table_matches_error_status():
    documented = {
        (int(status), code)
        for status, code in re.findall(r"^\| (\d{3}) \| `([a-z_]+)` \|", DOC, re.MULTILINE)
    }

    assert documented == {(status, code) for code, status in ERROR_STATUS.items()}


def test_service_error_codes_are_all_mapped_to_statuses():
    for code in (CODE_EMPTY_FILE, CODE_FILE_TOO_LARGE, CODE_NOT_TEXT):
        assert code in ERROR_STATUS


def test_every_error_code_has_a_documented_example():
    example_codes = {obj["error"]["code"] for name, obj in example_objects().items()
                     if name.startswith("error-")}

    assert example_codes == set(ERROR_STATUS)


def test_endpoint_paths_are_documented():
    for path in (HEALTH_PATH, ANALYZE_PATH, RESULT_PATH, REPORT_PATH):
        assert f"`{path}`" in DOC or f"`GET {path}`" in DOC or f"`POST {path}`" in DOC, path


def test_version_matches_the_code():
    assert API_VERSION == SCHEMA_VERSION
    assert f"**Version {API_VERSION}**" in DOC
    assert f'`"{SCHEMA_VERSION}"`' in DOC


def test_every_setting_variable_is_documented():
    variables = set(re.findall(r"BTLA_[A-Z_]+", Path(config_module.__file__).read_text()))

    assert variables
    for variable in variables:
        assert f"`{variable}`" in DOC, variable


def test_documented_limits_match_the_defaults():
    settings = Settings()

    assert settings.max_upload_bytes == 5 * 1024 * 1024 and "5 MiB" in DOC
    assert "5 242 880" in DOC
    assert settings.max_line_length == 4096 and "4 096" in DOC
    assert settings.store_max_items == 100 and "(default 100)" in DOC
    assert settings.store_ttl_seconds == 3600 and "(default 3600 s)" in DOC


def test_default_cors_origins_are_documented():
    for origin in Settings().cors_origins:
        assert origin in DOC


# --- every field of the real result is documented ---------------------------

def _leaf_paths(prefix, value):
    """Dotted paths of a result's fields (stopping at lists and the 'sources' map)."""
    if isinstance(value, dict) and prefix not in {"sources", "severity_counts"}:
        for key, child in value.items():
            yield from _leaf_paths(f"{prefix}.{key}" if prefix else key, child)
    else:
        yield prefix


def test_every_result_field_is_documented():
    result = example_objects()["analyze-response"]

    for path in _leaf_paths("", result):
        if path in {"time_span.first", "time_span.last"}:
            assert "`time_span.first` / `.last`" in DOC
        else:
            assert f"`{path}`" in DOC, f"result field {path} is not documented"


def test_every_finding_and_entry_field_is_documented():
    result = example_objects()["analyze-response"]

    for key in result["findings"][0]:
        assert f"| `{key}` |" in DOC, f"finding field {key} is not documented"
    for key in result["first_errors"][0]:
        assert f"`{key}`" in DOC, f"entry field {key} is not documented"
    for key in result["warnings"][0] if result["warnings"] else ("code", "message", "count"):
        assert f"`{key}`" in DOC
    for key in result["top_problems"][0]:
        assert f"`{key}`" in DOC
    for key in result["entries"][0]:
        assert f"`{key}`" in DOC, f"entries[] field {key} is not documented"


def test_every_health_field_is_documented():
    body = health_body(Settings(), 9)

    for key in body:
        assert f"`{key}`" in DOC
    for key in body["limits"]:
        assert f"`limits.{key}`" in DOC


# --- contract helpers -------------------------------------------------------

def test_error_body_always_has_details():
    assert error_body("x", "msg") == {"error": {"code": "x", "message": "msg", "details": {}}}
    assert error_body("x", "msg", {"a": 1})["error"]["details"] == {"a": 1}


def test_health_body_reflects_settings():
    settings = Settings(max_upload_bytes=1234, max_line_length=256, store_max_items=7,
                        store_ttl_seconds=99, max_result_entries=55)

    body = health_body(settings, 3)

    assert body["rule_count"] == 3
    assert body["limits"] == {
        "max_upload_bytes": 1234,
        "max_line_length": 256,
        "max_result_entries": 55,
        "max_stored_results": 7,
        "result_ttl_seconds": 99,
    }


def test_builtin_rule_count_in_the_document():
    assert json.loads(DOCUMENTED["health"])["rule_count"] == len(DEFAULT_RULES)


# --- the optional "redact" upload field --------------------------------------

@pytest.mark.parametrize("value, expected", [
    (None, True), ("true", True), ("TRUE", True), (" True ", True),
    ("false", False), ("False", False), (" false\t", False),
])
def test_parse_redact_accepts_only_true_and_false(value, expected):
    assert parse_redact(value) is expected


@pytest.mark.parametrize("value", ["", "yes", "no", "0", "1", "on", "truee", "null"])
def test_parse_redact_rejects_everything_else(value):
    with pytest.raises(ValueError, match="redact"):
        parse_redact(value)


def test_the_redact_field_and_its_error_are_documented():
    assert "`redact`" in DOC
    assert "details.field" in DOC


def test_default_cors_origins_in_the_document_match_the_code():
    from src.config import DEFAULT_CORS_ORIGINS

    for origin in DEFAULT_CORS_ORIGINS:
        assert f"`{origin}`" in DOC, f"{origin} is not documented"
