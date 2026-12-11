"""Analysis service: uploaded log bytes in, structured result and report out.

This is the layer a web API (or any other front end) calls. It has **no web
framework dependency** and does no I/O: it takes bytes and returns an
:class:`AnalysisRecord`. The record's ``result`` is a plain, JSON-serialisable
dictionary following the contract in ``docs/api-contract.md``.

Because the bytes come from an untrusted user, this layer validates them
(size, emptiness, binary content), truncates absurdly long lines, sanitises
the file name, and **always masks MAC addresses**. The raw upload is never
kept; only the masked result and report exist afterwards.
"""

import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence

from src.analyzer import analyze_entries
from src.config import Settings
from src.detectors import Finding, Rule
from src.parser import LogEntry, Severity, parse_lines
from src.privacy import redact_macs
from src.report import render_report

SCHEMA_VERSION = "1.0"
REPORT_URL_TEMPLATE = "/api/results/{analysis_id}/report"
DEFAULT_FILENAME = "uploaded-log"
MAX_FILENAME_LENGTH = 255
# If more than this share of decoded characters had to be replaced, the
# upload is not a text log.
MAX_REPLACEMENT_RATIO = 0.10

_ID_RE = re.compile(r"^[0-9a-f]{32}\Z")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")

# Machine-readable error codes (the web layer maps them to HTTP statuses).
CODE_EMPTY_FILE = "empty_file"
CODE_FILE_TOO_LARGE = "file_too_large"
CODE_NOT_TEXT = "unsupported_file_content"


class UploadError(Exception):
    """An upload was rejected.

    Attributes:
        code: Stable machine-readable error code.
        message: Human-readable explanation.
        details: Extra structured information (limits, sizes, ...).
    """

    def __init__(self, code: str, message: str, details: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


@dataclass(frozen=True)
class AnalysisRecord:
    """Everything stored about one finished analysis."""

    analysis_id: str
    created_at: str
    result: Dict[str, Any]
    report_markdown: str
    report_filename: str = field(default="")


def is_valid_analysis_id(value: str) -> bool:
    """True if ``value`` looks like an ID produced by :func:`new_analysis_id`."""
    return bool(_ID_RE.match(value))


def new_analysis_id() -> str:
    """Create a random analysis ID (32 lowercase hex characters)."""
    return uuid.uuid4().hex


def sanitize_filename(raw: Optional[str]) -> str:
    """Make an uploaded file name safe to show and store.

    Keeps only the last path component, removes control characters, masks MAC
    addresses, and limits the length. Falls back to a fixed name if nothing
    usable is left.
    """
    name = (raw or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = _CONTROL_CHARS_RE.sub("", name).strip()
    name = redact_macs(name)[:MAX_FILENAME_LENGTH].strip()
    return name or DEFAULT_FILENAME


def _decode(data: bytes, settings: Settings) -> str:
    """Validate that ``data`` is a text log and decode it as UTF-8."""
    if len(data) > settings.max_upload_bytes:
        raise UploadError(
            CODE_FILE_TOO_LARGE,
            f"The file is larger than the {settings.max_upload_bytes} byte limit.",
            {"max_bytes": settings.max_upload_bytes, "received_bytes": len(data)},
        )
    if not data.strip():
        raise UploadError(CODE_EMPTY_FILE, "The file is empty.")
    if b"\x00" in data:
        raise UploadError(
            CODE_NOT_TEXT,
            "The file looks binary (it contains NUL bytes). Upload a plain-text "
            "UTF-8 log, for example the output of 'dmesg' or 'journalctl'.",
        )
    text = data.decode("utf-8", errors="replace")
    if text.count("�") > MAX_REPLACEMENT_RATIO * len(text):
        raise UploadError(
            CODE_NOT_TEXT,
            "The file is not valid UTF-8 text. Upload a plain-text UTF-8 log.",
        )
    return text.lstrip("﻿")


def _split_lines(text: str, max_line_length: int) -> "tuple[List[str], int]":
    """Split text into lines, truncating over-long ones.

    Returns the lines and how many were truncated.
    """
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    truncated = 0
    for index, line in enumerate(lines):
        if len(line) > max_line_length:
            lines[index] = line[:max_line_length]
            truncated += 1
    return lines, truncated


def _entry_dict(entry: LogEntry) -> Dict[str, Any]:
    return {
        "timestamp": entry.timestamp,
        "source": entry.source,
        "message": redact_macs(entry.message),
    }


def _finding_dict(finding: Finding) -> Dict[str, Any]:
    rule = finding.rule
    return {
        "rule": rule.name,
        "title": rule.title,
        "category": rule.category,
        "severity": rule.severity.value,
        "count": finding.count,
        "advice": rule.advice,
        "first_seen": _entry_dict(finding.first),
        "last_seen": _entry_dict(finding.last),
    }


def _warnings(
    truncated: int, unrecognised: int, had_replacements: bool, settings: Settings
) -> List[Dict[str, Any]]:
    """Notes about the upload that did not stop the analysis."""
    warnings: List[Dict[str, Any]] = []
    if truncated:
        warnings.append({
            "code": "truncated_lines",
            "message": f"{truncated} line(s) longer than {settings.max_line_length} "
                       "characters were truncated.",
            "count": truncated,
        })
    if unrecognised:
        warnings.append({
            "code": "unrecognised_lines",
            "message": f"{unrecognised} line(s) were not in a recognised log format "
                       "and were analysed as plain text.",
            "count": unrecognised,
        })
    if had_replacements:
        warnings.append({
            "code": "invalid_utf8",
            "message": "Some bytes were not valid UTF-8 and were replaced.",
            "count": None,
        })
    return warnings


def analyze_upload(
    data: bytes,
    filename: Optional[str] = None,
    settings: Optional[Settings] = None,
    rules: Optional[Sequence[Rule]] = None,
    now: Optional[datetime] = None,
    analysis_id: Optional[str] = None,
) -> AnalysisRecord:
    """Validate and analyze an uploaded log.

    Args:
        data: The raw uploaded bytes.
        filename: The client-supplied file name (sanitised before use).
        settings: Limits; defaults to :class:`~src.config.Settings` defaults.
        rules: Detection rules; defaults to the built-in rules.
        now: Creation time (UTC); defaults to the current time. For tests.
        analysis_id: ID to use; defaults to a new random ID. For tests.

    Returns:
        An :class:`AnalysisRecord` whose ``result`` follows the API contract.

    Raises:
        UploadError: If the upload is empty, too large, or not a text log.
    """
    settings = settings or Settings()
    created = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    analysis_id = analysis_id or new_analysis_id()
    display_name = sanitize_filename(filename)

    text = _decode(data, settings)
    lines, truncated = _split_lines(text, settings.max_line_length)
    entries = list(parse_lines(lines))
    if not entries:
        raise UploadError(CODE_EMPTY_FILE, "The file contains no log lines.")

    analysis = analyze_entries(entries, top_n=settings.top_n, rules=rules)
    summary = analysis.summary
    unrecognised = sum(1 for e in entries if e.timestamp is None)
    report_filename = f"bluetooth-report-{analysis_id[:8]}.md"
    errors = [e for e in entries if e.severity is Severity.ERROR][: settings.max_errors]

    result: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "analysis_id": analysis_id,
        "created_at": created.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "redacted": True,
        "source": {
            "filename": display_name,
            "size_bytes": len(data),
            "unrecognised_lines": unrecognised,
            "truncated_lines": truncated,
        },
        "summary": {
            "total_entries": summary.total,
            "severity_counts": {sev.value: n for sev, n in summary.by_severity.items()},
            "time_span": {
                "first": summary.first_timestamp,
                "last": summary.last_timestamp,
            },
            "sources": {redact_macs(name): n for name, n in summary.by_source.items()},
            "finding_count": len(analysis.findings),
            "top_problems": [
                {"message": redact_macs(p.message), "severity": p.severity.value, "count": p.count}
                for p in summary.top_problems
            ],
        },
        "findings": [_finding_dict(f) for f in analysis.findings],
        "first_errors": [_entry_dict(e) for e in errors],
        "warnings": _warnings(truncated, unrecognised, "�" in text, settings),
        "report": {
            "available": True,
            "format": "markdown",
            "filename": report_filename,
            "url": REPORT_URL_TEMPLATE.format(analysis_id=analysis_id),
        },
    }

    report = render_report(
        analysis.entries,
        analysis.findings,
        summary,
        source_name=display_name,
        redact=True,
        generated_at=created,
        max_errors=settings.max_errors,
    )
    return AnalysisRecord(
        analysis_id=analysis_id,
        created_at=result["created_at"],
        result=result,
        report_markdown=report,
        report_filename=report_filename,
    )
