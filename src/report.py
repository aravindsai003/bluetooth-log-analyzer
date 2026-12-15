"""Turn analysis results into a readable Markdown report and save it."""

import json
import re
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Sequence, Union

from src.detectors import Finding
from src.parser import LogEntry, Severity
from src.privacy import redact_macs
from src.stats import Summary

DEFAULT_REPORT_DIR = "reports"


class ReportWriteError(Exception):
    """Raised when a report cannot be written to disk."""


def _inline(text: str, redact: bool) -> str:
    """Make text safe to place inside Markdown backticks on one line."""
    if redact:
        text = redact_macs(text)
    return " ".join(text.replace("`", "'").split())


def _describe(entry: LogEntry, redact: bool) -> str:
    """One-line description of an entry: ``timestamp  source: message``."""
    parts = []
    if entry.timestamp:
        parts.append(f"[{entry.timestamp}]")
    prefix = f"{entry.source}: " if entry.source else ""
    parts.append(f"{prefix}{entry.message}")
    return _inline(" ".join(parts), redact)


def render_report(
    entries: Sequence[LogEntry],
    findings: Sequence[Finding],
    summary: Summary,
    source_name: str,
    *,
    redact: bool = True,
    generated_at: Optional[datetime] = None,
    max_errors: int = 10,
) -> str:
    """Build the Markdown report text.

    Args:
        entries: All parsed entries (used for the "first errors" section).
        findings: Output of :func:`src.detectors.detect_failures`.
        summary: Output of :func:`src.stats.summarize`.
        source_name: Label for the analysed log, e.g. a file name.
        redact: Mask MAC addresses (default True, so reports are safe to share).
        generated_at: When the report was made; omitted from the report if None.
        max_errors: How many of the first ERROR entries to list.
    """
    lines: List[str] = ["# Bluetooth Log Analysis Report", ""]
    lines.append(f"- **Source:** `{_inline(source_name, redact)}`")
    if generated_at is not None:
        # A timezone-aware time (such as UTC from the API) shows its zone name.
        time_format = "%Y-%m-%d %H:%M:%S" + (" %Z" if generated_at.tzinfo else "")
        lines.append(f"- **Generated:** {generated_at.strftime(time_format)}")
    lines.append(f"- **Entries analysed:** {summary.total}")
    if summary.first_timestamp is not None:
        lines.append(
            f"- **Time span:** `{summary.first_timestamp}` to `{summary.last_timestamp}`"
        )
    lines.append("")

    lines += ["## Summary", "", "| Severity | Count |", "|---|---|"]
    for severity in Severity:
        lines.append(f"| {severity.value} | {summary.by_severity.get(severity, 0)} |")
    lines.append("")

    if summary.by_source:
        lines += ["Entries by source: " + ", ".join(
            f"`{_inline(name, redact)}` ({count})" for name, count in summary.by_source.items()
        ), ""]

    lines += ["## Detected failures", ""]
    if not findings:
        lines += ["No known Bluetooth failure patterns were detected.", ""]
    for number, finding in enumerate(findings, start=1):
        plural = "occurrence" if finding.count == 1 else "occurrences"
        lines += [
            f"### {number}. {finding.rule.title} ({finding.count} {plural})",
            "",
            f"- **Rule:** `{finding.rule.name}`",
            f"- **Category:** `{finding.rule.category}`",
            f"- **Severity:** {finding.rule.severity.value}",
            f"- **First seen:** `{_describe(finding.first, redact)}`",
            f"- **Suggested first step:** {finding.rule.advice}",
            "",
        ]

    if summary.top_problems:
        lines += ["## Most repeated problems", ""]
        for problem in summary.top_problems:
            lines.append(
                f"- {problem.count} x {problem.severity.value}: "
                f"`{_inline(problem.message, redact)}`"
            )
        lines.append("")

    errors = [e for e in entries if e.severity is Severity.ERROR][:max(max_errors, 0)]
    if errors:
        lines += [f"## First {len(errors)} error entries", ""]
        lines += [f"- `{_describe(e, redact)}`" for e in errors]
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def render_json(
    entries: Sequence[LogEntry],
    findings: Sequence[Finding],
    summary: Summary,
    source_name: str,
    *,
    redact: bool = True,
    generated_at: Optional[datetime] = None,
    max_errors: int = 10,
) -> str:
    """Build the same report as :func:`render_report`, as JSON for other programs.

    The arguments are identical to :func:`render_report`. The result is a JSON
    object with these keys: ``source``, ``generated_at`` (or null),
    ``redacted``, ``total_entries``, ``time_span`` (``first``/``last``),
    ``severity_counts``, ``sources``, ``findings``, ``top_problems`` and
    ``first_errors``. MAC addresses are masked in every text value unless
    ``redact`` is False.
    """

    def text(value: str) -> str:
        return redact_macs(value) if redact else value

    def entry_dict(entry: LogEntry) -> dict:
        return {
            "timestamp": entry.timestamp,
            "source": entry.source,
            "message": text(entry.message),
        }

    errors = [e for e in entries if e.severity is Severity.ERROR][:max(max_errors, 0)]
    document = {
        "source": text(source_name),
        "generated_at": (
            generated_at.strftime("%Y-%m-%dT%H:%M:%S") if generated_at else None
        ),
        "redacted": redact,
        "total_entries": summary.total,
        "time_span": {
            "first": summary.first_timestamp,
            "last": summary.last_timestamp,
        },
        "severity_counts": {sev.value: n for sev, n in summary.by_severity.items()},
        "sources": {text(name): count for name, count in summary.by_source.items()},
        "findings": [
            {
                "rule": f.rule.name,
                "title": f.rule.title,
                "category": f.rule.category,
                "severity": f.rule.severity.value,
                "count": f.count,
                "advice": f.rule.advice,
                "first_seen": entry_dict(f.first),
            }
            for f in findings
        ],
        "top_problems": [
            {"message": text(p.message), "severity": p.severity.value, "count": p.count}
            for p in summary.top_problems
        ],
        "first_errors": [entry_dict(e) for e in errors],
    }
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


def default_report_path(
    source_name: str,
    directory: Union[str, Path] = DEFAULT_REPORT_DIR,
    now: Optional[datetime] = None,
) -> Path:
    """Build ``<directory>/report_<name>_<YYYYmmdd-HHMMSS>.md``.

    Characters other than letters, digits, ``.``, ``_`` and ``-`` in the log
    name are replaced with ``_`` so the file name is always safe.
    """
    stem = re.sub(r"[^A-Za-z0-9._-]", "_", Path(source_name).stem) or "log"
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    return Path(directory) / f"report_{stem}_{stamp}.md"


def write_report(content: str, path: Union[str, Path]) -> Path:
    """Write the report to ``path`` (creating folders) and return the path.

    An existing file at ``path`` is overwritten.

    Raises:
        ReportWriteError: If the file or its folder cannot be created.
    """
    target = Path(path)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    except OSError as exc:
        raise ReportWriteError(f"Cannot write report to {target}: {exc}") from exc
    return target
