"""Tests for src/storage/base.py (facts read from a result; no database involved)."""

from src.service import AnalysisRecord
from src.storage.base import facts_from_record, format_utc, listed_from_record


def _record(result):
    return AnalysisRecord("0" * 32, "2026-12-15T05:30:00Z", result, "# r\n", "report.md")


def test_format_utc_matches_the_api_timestamp_style():
    assert format_utc(0) == "1970-01-01T00:00:00Z"
    assert format_utc(1_800_000_000.9) == "2027-01-15T08:00:00Z"


def test_a_minimal_result_gives_empty_facts_not_an_error():
    facts = facts_from_record(_record({}))

    assert facts.source == "" and facts.redacted is True
    assert facts.total_entries == 0 and facts.finding_count == 0 and facts.findings == []
    assert facts.severity_counts == {"ERROR": 0, "WARNING": 0, "INFO": 0}
    assert facts.first_timestamp is None and facts.last_timestamp is None


def test_wrongly_typed_parts_are_ignored():
    facts = facts_from_record(_record({
        "severity_counts": "nope", "time_span": [], "upload": 5, "findings": "x",
        "total_entries": "12", "source": 7,
    }))

    assert facts.total_entries == 0 and facts.source == "" and facts.findings == []


def test_findings_are_numbered_without_gaps_and_junk_is_skipped():
    facts = facts_from_record(_record({"findings": [
        {"rule": "a", "count": 2}, "junk", None, {"rule": "b", "first_seen": "1.0"},
    ]}))

    assert [(f.position, f.rule, f.occurrences, f.first_seen) for f in facts.findings] == [
        (0, "a", 2, None), (1, "b", 0, "1.0"),
    ]
    assert facts.finding_count == 2


def test_first_and_last_seen_keep_only_the_timestamp_of_the_entry():
    facts = facts_from_record(_record({"findings": [{
        "rule": "a",
        "first_seen": {"timestamp": "3.5", "source": "Bluetooth", "message": "m", "severity": "ERROR"},
        "last_seen": {"timestamp": None, "message": "m"},
    }]}))

    (finding,) = facts.findings
    assert (finding.first_seen, finding.last_seen) == ("3.5", None)


def test_listed_from_record_uses_the_save_time_for_expiry():
    record = _record({"source": "bt.log", "redacted": False, "total_entries": 3,
                      "severity_counts": {"ERROR": 1, "WARNING": 1, "INFO": 1}, "findings": [{"rule": "x"}]})

    item = listed_from_record(record, saved_at_seconds=1_800_000_000, ttl_seconds=3600)

    assert item.expires_at == "2027-01-15T09:00:00Z"
    assert item.generated_at == "2026-12-15T05:30:00Z"
    assert (item.source, item.redacted, item.total_entries, item.finding_count) == ("bt.log", False, 3, 1)
    assert item.severity_counts == {"ERROR": 1, "WARNING": 1, "INFO": 1}
    assert item.report_filename == "report.md"
