"""Analysis service: uploaded log bytes in, structured result and report out.

This is the layer a web API (or any other front end) calls. It has **no web
framework dependency** and does no I/O: it takes bytes and returns an
:class:`AnalysisRecord`. The record's ``result`` is a plain, JSON-serialisable
dictionary following the contract in ``docs/api-contract.md``.

Because the bytes come from an untrusted user, this layer validates them
(size, emptiness, binary content), truncates absurdly long lines, sanitises
the file name, and masks MAC addresses by default (``redact=False`` keeps
them, for a user who asked for it). The raw upload is never kept; only the
result and report exist afterwards.
"""

import re
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence

from src.analyzer import analyze_entries
from src.config import DEFAULT_MAX_LINES, Settings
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
# Unicode categories removed from file names: control, format (bidi overrides, zero-width),
# line and paragraph separators, and lone surrogates (which cannot be stored as UTF-8).
_UNSAFE_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp", "Cs"})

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

    Keeps only the last path component, removes control characters (including
    Unicode ones: line separators and the invisible "right-to-left override"
    that can make a name look like another one), masks MAC addresses, and limits
    the length. Falls back to a fixed name if nothing usable is left, or if the
    name is only dots.
    """
    name = (raw or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(ch for ch in name if unicodedata.category(ch) not in _UNSAFE_CATEGORIES)
    name = _CONTROL_CHARS_RE.sub("", name).strip()
    name = redact_macs(name)[:MAX_FILENAME_LENGTH].strip()
    if not name.strip("."):
        return DEFAULT_FILENAME
    return name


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


def _split_lines(
    text: str, max_line_length: int, max_lines: int = DEFAULT_MAX_LINES
) -> "tuple[List[str], int]":
    """Split text into lines, truncating over-long ones.

    Returns the lines and how many were truncated.

    Raises:
        UploadError: ``file_too_large`` if the text has more than ``max_lines``
            lines. The check comes before the split, so a file made of millions
            of tiny lines costs almost nothing to refuse.
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    line_count = text.count("\n") + (0 if text.endswith("\n") else 1)
    if line_count > max_lines:
        raise UploadError(
            CODE_FILE_TOO_LARGE,
            f"The file has more than {max_lines} lines.",
            {"max_lines": max_lines},
        )
    lines = text.split("\n")
    truncated = 0
    for index, line in enumerate(lines):
        if len(line) > max_line_length:
            lines[index] = line[:max_line_length]
            truncated += 1
    return lines, truncated


Text = Callable[[str], str]


def _identity(value: str) -> str:
    return value


def _entry_dict(entry: LogEntry, text: Text) -> Dict[str, Any]:
    return {
        "timestamp": entry.timestamp,
        "source": entry.source,
        "message": text(entry.message),
    }


def _finding_dict(finding: Finding, text: Text) -> Dict[str, Any]:
    rule = finding.rule
    return {
        "rule": rule.name,
        "title": rule.title,
        "category": rule.category,
        "severity": rule.severity.value,
        "count": finding.count,
        "advice": rule.advice,
        "first_seen": _entry_dict(finding.first, text),
        "last_seen": _entry_dict(finding.last, text),
    }


_SELECTION_RANK = {Severity.ERROR: 0, Severity.WARNING: 1}  # everything else ranks 2


def _select_entries(entries: Sequence[LogEntry], limit: int) -> "tuple[List[LogEntry], bool]":
    """Choose which entries go into the result.

    Everything is kept when it fits. Otherwise errors come first, then
    warnings, then the rest, each in log order, until ``limit`` is reached;
    the chosen entries are returned in their original log order.

    Returns:
        ``(chosen entries, truncated)``.
    """
    if len(entries) <= limit:
        return list(entries), False
    ranked = sorted(
        range(len(entries)),
        key=lambda i: (_SELECTION_RANK.get(entries[i].severity, 2), i),
    )
    chosen = sorted(ranked[:limit])
    return [entries[i] for i in chosen], True


def _entries_list(
    entries: Sequence[LogEntry], findings: Sequence[Finding], limit: int, text: Text
) -> "tuple[List[Dict[str, Any]], int, bool]":
    """Build ``entries[]``: each entry with the names of the rules it matched."""
    rules_by_entry: Dict[int, List[str]] = {}
    for finding in findings:
        for entry in finding.entries:
            rules_by_entry.setdefault(id(entry), []).append(finding.rule.name)
    chosen, truncated = _select_entries(entries, limit)
    rows = [
        {
            "timestamp": e.timestamp,
            "source": text(e.source) if e.source is not None else None,
            "message": text(e.message),
            "severity": e.severity.value,
            "rules": rules_by_entry.get(id(e), []),
        }
        for e in chosen
    ]
    return rows, len(entries), truncated


def _warnings(
    truncated: int,
    unrecognised: int,
    had_replacements: bool,
    settings: Settings,
    redact: bool = True,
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
    if not redact:
        warnings.append({
            "code": "unredacted",
            "message": "MAC addresses are NOT masked in this result, its report and the saved "
                       "history entry. Do not share them; delete the analysis when you are done.",
            "count": None,
        })
    return warnings


_KERNEL_LINE = re.compile(r"^(?:\[\s*\d{1,10}\.\d{1,6}\]\s+)?Linux version ([A-Za-z0-9._+~:-]{1,80})")


def _kernel_version(entries) -> Optional[str]:
    """The kernel version from the boot banner (``Linux version 6.11.4-300.fc41.x86_64 ...``).

    Only the version word is kept, never the rest of the line (it names the build host and user).
    ``None`` when the log has no banner: dmesg loses it once its buffer wraps.
    """
    for entry in entries:
        found = _KERNEL_LINE.match(entry.message.lstrip())
        if found:
            return found.group(1)
    return None


def analyze_upload(
    data: bytes,
    filename: Optional[str] = None,
    settings: Optional[Settings] = None,
    rules: Optional[Sequence[Rule]] = None,
    now: Optional[datetime] = None,
    analysis_id: Optional[str] = None,
    redact: bool = True,
) -> AnalysisRecord:
    """Validate and analyze an uploaded log.

    Args:
        data: The raw uploaded bytes.
        filename: The client-supplied file name (sanitised before use).
        settings: Limits; defaults to :class:`~src.config.Settings` defaults.
        rules: Detection rules; defaults to the built-in rules.
        now: Creation time (UTC); defaults to the current time. For tests.
        analysis_id: ID to use; defaults to a new random ID. For tests.
        redact: Mask MAC addresses in every text value (default). The upload's
            file name is always masked.

    Returns:
        An :class:`AnalysisRecord` whose ``result`` follows the API contract.

    Raises:
        UploadError: If the upload is empty, too large, or not a text log.
    """
    settings = settings or Settings()
    created = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    analysis_id = analysis_id or new_analysis_id()
    display_name = sanitize_filename(filename)

    decoded = _decode(data, settings)
    lines, truncated = _split_lines(decoded, settings.max_line_length, settings.max_lines)
    entries = list(parse_lines(lines))
    if not entries:
        raise UploadError(CODE_EMPTY_FILE, "The file contains no log lines.")

    analysis = analyze_entries(entries, top_n=settings.top_n, rules=rules)
    summary = analysis.summary
    text: Text = redact_macs if redact else _identity
    unrecognised = sum(1 for e in entries if e.timestamp is None)
    report_filename = f"bluetooth-report-{analysis_id[:8]}.md"
    errors = [e for e in entries if e.severity is Severity.ERROR][: settings.max_errors]
    entry_rows, entries_total, entries_truncated = _entries_list(
        entries, analysis.findings, settings.max_result_entries, text
    )
    sources: Dict[str, int] = {}
    for name, count in summary.by_source.items():
        sources[text(name)] = sources.get(text(name), 0) + count

    result: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "analysis_id": analysis_id,
        "generated_at": created.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "redacted": redact,
        "source": display_name,
        "upload": {
            "size_bytes": len(data),
            "unrecognised_lines": unrecognised,
            "truncated_lines": truncated,
        },
        "total_entries": summary.total,
        "time_span": {
            "first": summary.first_timestamp,
            "last": summary.last_timestamp,
        },
        "kernel_version": _kernel_version(entries),
        "severity_counts": {sev.value: n for sev, n in summary.by_severity.items()},
        "sources": sources,
        "finding_count": len(analysis.findings),
        "top_problems": [
            {"message": text(p.message), "severity": p.severity.value, "count": p.count}
            for p in summary.top_problems
        ],
        "findings": [_finding_dict(f, text) for f in analysis.findings],
        "first_errors": [_entry_dict(e, text) for e in errors],
        "warnings": _warnings(truncated, unrecognised, "�" in decoded, settings, redact),
        "entries": entry_rows,
        "entries_total": entries_total,
        "entries_truncated": entries_truncated,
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
        redact=redact,
        generated_at=created,
        max_errors=settings.max_errors,
    )
    return AnalysisRecord(
        analysis_id=analysis_id,
        created_at=result["generated_at"],
        result=result,
        report_markdown=report,
        report_filename=report_filename,
    )
