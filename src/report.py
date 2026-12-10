"""Turn analysis results into a readable Markdown report and save it."""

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
        lines.append(f"- **Generated:** {generated_at.strftime('%Y-%m-%d %H:%M:%S')}")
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
            f"{_inline(name, redact)} ({count})" for name, count in summary.by_source.items()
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
