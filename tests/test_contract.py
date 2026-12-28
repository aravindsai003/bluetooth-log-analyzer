"""Keeps docs/api-contract.md and the code in agreement.

If one of these tests fails, either the code changed (update the document and
tell the web developer) or the document was edited by hand (fix it). See
tests/contract_examples.py for how to regenerate the examples.
"""

import json
import re
from pathlib import Path

import pytest

from src import compare as compare_module
from src import config as config_module
from src.config import Settings
from src.contract import (
    COMPARE_PATH,
    COMPARE_REPORT_PATH,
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
    for path in (HEALTH_PATH, ANALYZE_PATH, RESULT_PATH, REPORT_PATH, COMPARE_PATH, COMPARE_REPORT_PATH):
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


# --- the history list: pagination and response body ---------------------------

def test_pagination_defaults():
    from src.contract import parse_pagination

    assert parse_pagination(None, None) == (50, 0)


@pytest.mark.parametrize("limit,offset,expected", [
    ("1", "0", (1, 0)), ("200", "0", (200, 0)), ("50", "25", (50, 25)), ("007", "010", (7, 10)),
    ("10", None, (10, 0)), (None, "3", (50, 3)), ("5", "999999999", (5, 999999999)),
])
def test_pagination_accepts(limit, offset, expected):
    from src.contract import parse_pagination

    assert parse_pagination(limit, offset) == expected


@pytest.mark.parametrize("bad", ["0", "201", "-1", "+5", "1.5", "1e2", " 5", "5 ", "", "abc", "1_0", "٣", "1000000000", "10\n"])
def test_pagination_rejects_a_bad_limit(bad):
    from src.contract import PaginationError, parse_pagination

    with pytest.raises(PaginationError) as info:
        parse_pagination(bad, None)

    assert info.value.field == "limit"
    assert "1 to 200" in str(info.value)


@pytest.mark.parametrize("bad", ["-1", "+5", "1.5", " 5", "", "abc", "1_0", "٣", "1000000000", "5\n"])
def test_pagination_rejects_a_bad_offset(bad):
    from src.contract import PaginationError, parse_pagination

    with pytest.raises(PaginationError) as info:
        parse_pagination(None, bad)

    assert info.value.field == "offset"


def test_the_list_body_has_exactly_the_documented_fields_in_order():
    from datetime import datetime, timezone

    from src.contract import list_body
    from src.service import analyze_upload
    from src.storage.base import ResultPage, listed_from_record

    record = analyze_upload(
        (Path(__file__).resolve().parent.parent / "sample_logs" / "dmesg_sample.log").read_bytes(),
        "dmesg_sample.log", analysis_id="a" * 32,
        now=datetime(2026, 12, 15, 5, 30, tzinfo=timezone.utc),
    )
    item = listed_from_record(record, saved_at_seconds=1_800_000_000, ttl_seconds=3600)

    body = list_body(ResultPage(items=[item], total=7), limit=50, offset=0)

    assert list(body) == ["items", "total", "limit", "offset"]
    assert (body["total"], body["limit"], body["offset"]) == (7, 50, 0)
    (entry,) = body["items"]
    assert list(entry) == [
        "analysis_id", "source", "generated_at", "expires_at", "redacted", "total_entries",
        "severity_counts", "finding_count", "report",
    ]
    assert list(entry["report"]) == ["available", "filename", "url"]
    assert entry["report"] == {
        "available": True,
        "filename": "bluetooth-report-aaaaaaaa.md",
        "url": "/api/results/" + "a" * 32 + "/report",
    }
    assert entry["generated_at"] == "2026-12-15T05:30:00Z"
    assert entry["expires_at"] == "2027-01-15T09:00:00Z"
    assert entry["severity_counts"] == record.result["severity_counts"]
    assert entry["finding_count"] == record.result["finding_count"]
    assert entry["total_entries"] == record.result["total_entries"]
    assert entry["redacted"] is True
    json.dumps(body)  # serialisable as is


# --- build comparison (section 3.8) -----------------------------------------

def _compare_section():
    start = DOC.index("### 3.8 Comparing two builds")
    return DOC[start:DOC.index("## 4. The analysis result object")]


def test_every_comparison_field_is_documented():
    section = _compare_section()
    comparison = example_objects()["compare-response"]

    for key in comparison:
        assert f"`{key}`" in section or f"`{key}." in section, f"comparison field {key} is not documented"
    for key in comparison["baseline"]:
        assert f"`{key}`" in section, f"build field {key} is not documented"
    for key in comparison["verdict"]:
        assert f"`verdict.{key}`" in section, f"verdict field {key} is not documented"
    for key in comparison["summary"]:
        assert f"`{key}`" in section
    for key in comparison["problems"][0]:
        assert f"| `{key}` |" in section or f"`{key}`" in section, f"problem field {key}"
    for key in comparison["problems"][0]["candidate"]:
        assert f"`{key}`" in section
    for key in comparison["categories"][0]:
        assert f"`{key}`" in section, f"category field {key}"
    for key in comparison["log_size"]:
        assert f"`{key}`" in section
    for key in comparison["report"]:
        assert f"`{key}`" in section


def test_every_comparison_warning_code_is_documented():
    section = _compare_section()
    for code in (
        compare_module.WARN_IDENTICAL, compare_module.WARN_SIZE, compare_module.WARN_ORDER,
        compare_module.WARN_REDACTION, compare_module.WARN_UNMATCHED,
    ):
        assert f"`{code}`" in section, code


def test_documented_comparison_example_is_a_real_comparison_of_the_sample_logs():
    comparison = example_objects()["compare-response"]

    assert comparison["baseline"]["source"] == "compare_baseline.log"
    assert comparison["candidate"]["source"] == "compare_candidate.log"
    assert comparison["report"]["url"].startswith(COMPARE_REPORT_PATH + "?baseline=")
    assert comparison["report"]["filename"].startswith("bluetooth-compare-")
    assert comparison["schema_version"] == "1.0"


def test_comparison_policy_and_limits_are_documented():
    section = _compare_section()
    for text in ("error-level", "never fail", "per_1000", "`invalid_request`", "`not_found`",
                 "python -m src.compare_cli", "--fail-on-regression"):
        assert text in section, text


def test_compare_example_file_for_the_frontend_is_current():
    """docs/examples/compare-response.json is what the frontend copies into its demo data."""
    path = DOC_PATH.parent / "examples" / "compare-response.json"

    assert json.loads(path.read_text(encoding="utf-8")) == example_objects()["compare-response"]


def test_the_contract_doc_is_exactly_what_the_template_builds():
    """Edit docs/api-contract.template.md and run tools/build_contract_doc.py, never the doc itself."""
    import importlib.util
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    spec = importlib.util.spec_from_file_location("build_contract_doc", root / "tools" / "build_contract_doc.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    built = module.build_text()

    assert (root / "docs" / "api-contract.md").read_text(encoding="utf-8") == built
