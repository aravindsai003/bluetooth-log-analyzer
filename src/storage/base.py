"""What the API needs from the place analyses are kept: no SQL, no framework.

Every store (memory, files, SQLite, and any future database) offers the same
four operations, so the web layer never knows which one it is talking to. This
module also holds the one function that reads an analysis' searchable facts out
of its result, so every store derives them the same way.

The facts kept here are only what a result already contains (it is the same
data the API returns). The raw uploaded log is never part of a record.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Protocol

from src.service import AnalysisRecord

SEVERITIES = ("ERROR", "WARNING", "INFO")
TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


class StorageError(Exception):
    """Raised when a store cannot be opened or used (bad path, damaged database, ...)."""


# Which limit a refused save hit (``StorageFullError.scope``).
SCOPE_USER = "user"      # the person's own quota
SCOPE_SERVER = "server"  # the global stored-data budget
SCOPE_DISK = "disk"      # the free-disk reserve, or the disk itself is full


class StorageFullError(StorageError):
    """Raised when a save would pass a storage limit. Nothing was stored and nothing was changed.

    Attributes:
        scope: ``"user"``, ``"server"`` or ``"disk"`` (see the ``SCOPE_*`` constants).
    """

    def __init__(self, scope: str, message: str = "") -> None:
        super().__init__(message or f"storage is full ({scope})")
        self.scope = scope


@dataclass(frozen=True)
class ListedAnalysis:
    """One row of the history list: a summary of a stored analysis."""

    analysis_id: str
    source: str
    generated_at: str
    expires_at: str
    redacted: bool
    total_entries: int
    severity_counts: Dict[str, int]
    finding_count: int
    report_filename: str


@dataclass(frozen=True)
class ResultPage:
    """One page of the history list, newest first.

    ``total`` counts every stored (unexpired) analysis, not just this page.
    """

    items: List[ListedAnalysis]
    total: int


class AnalysisRepository(Protocol):
    """The operations the API uses on a store."""

    def save(self, record: AnalysisRecord) -> None:
        """Keep a record, replacing any record with the same ID."""

    def get(self, analysis_id: str) -> Optional[AnalysisRecord]:
        """Return the record, or None if it is unknown, expired or deleted."""

    def list(self, limit: int, offset: int) -> ResultPage:
        """Return one page of summaries, newest first."""

    def delete(self, analysis_id: str) -> bool:
        """Remove an analysis completely. False if it was unknown, expired or already deleted."""


@dataclass(frozen=True)
class FindingRow:
    """One detected failure of an analysis, ready to be stored."""

    position: int
    rule: str
    title: str
    category: str
    severity: str
    occurrences: int
    advice: str
    first_seen: Optional[str]
    last_seen: Optional[str]


@dataclass(frozen=True)
class RecordFacts:
    """The facts of an analysis that stores keep next to the full result."""

    schema_version: str
    source: str
    redacted: bool
    size_bytes: int
    total_entries: int
    severity_counts: Dict[str, int]
    finding_count: int
    first_timestamp: Optional[str]
    last_timestamp: Optional[str]
    findings: List[FindingRow]


def format_utc(epoch_seconds: float) -> str:
    """Format a Unix time as the API's UTC timestamp, e.g. ``2026-12-15T05:30:00Z``."""
    return datetime.fromtimestamp(epoch_seconds, timezone.utc).strftime(TIMESTAMP_FORMAT)


def _int(value: Any) -> int:
    if isinstance(value, bool):
        return int(value)
    return value if isinstance(value, int) else 0


def _text(value: Any, default: str = "") -> str:
    return value if isinstance(value, str) else default


def _optional_text(value: Any) -> Optional[str]:
    return value if isinstance(value, str) else None


def _seen_timestamp(value: Any) -> Optional[str]:
    """The timestamp of a finding's first or last matching entry.

    In a result, ``first_seen`` and ``last_seen`` are whole log entries
    (``{"timestamp": ..., "message": ...}``); only the timestamp is indexed.
    """
    if isinstance(value, dict):
        return _optional_text(value.get("timestamp"))
    return _optional_text(value)


def facts_from_record(record: AnalysisRecord) -> RecordFacts:
    """Read the facts out of a record's result.

    Missing or wrongly typed parts fall back to empty values instead of
    failing, so a store never refuses a record because of a field it only
    indexes.
    """
    result = record.result
    counts = result.get("severity_counts")
    counts = counts if isinstance(counts, dict) else {}
    severity_counts = {name: _int(counts.get(name)) for name in SEVERITIES}
    span = result.get("time_span")
    span = span if isinstance(span, dict) else {}
    upload = result.get("upload")
    upload = upload if isinstance(upload, dict) else {}
    raw_findings = result.get("findings")
    raw_findings = raw_findings if isinstance(raw_findings, list) else []

    findings = []
    for item in raw_findings:
        if not isinstance(item, dict):
            continue
        findings.append(
            FindingRow(
                position=len(findings),
                rule=_text(item.get("rule")),
                title=_text(item.get("title")),
                category=_text(item.get("category")),
                severity=_text(item.get("severity")),
                occurrences=_int(item.get("count")),
                advice=_text(item.get("advice")),
                first_seen=_seen_timestamp(item.get("first_seen")),
                last_seen=_seen_timestamp(item.get("last_seen")),
            )
        )
    return RecordFacts(
        schema_version=_text(result.get("schema_version")),
        source=_text(result.get("source")),
        redacted=bool(result.get("redacted", True)),
        size_bytes=_int(upload.get("size_bytes")),
        total_entries=_int(result.get("total_entries")),
        severity_counts=severity_counts,
        finding_count=len(findings),
        first_timestamp=_optional_text(span.get("first")),
        last_timestamp=_optional_text(span.get("last")),
        findings=findings,
    )


def listed_from_record(
    record: AnalysisRecord, saved_at_seconds: float, ttl_seconds: float
) -> ListedAnalysis:
    """Build a history row from a full record (for stores that keep whole records)."""
    facts = facts_from_record(record)
    return ListedAnalysis(
        analysis_id=record.analysis_id,
        source=facts.source,
        generated_at=record.created_at,
        expires_at=format_utc(saved_at_seconds + ttl_seconds),
        redacted=facts.redacted,
        total_entries=facts.total_entries,
        severity_counts=facts.severity_counts,
        finding_count=facts.finding_count,
        report_filename=record.report_filename,
    )
