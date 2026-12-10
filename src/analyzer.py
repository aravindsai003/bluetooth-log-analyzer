"""Coordinate the analysis pipeline and provide the command-line interface.

Pipeline::

    log file --> read_log_file --> detect_failures --> summarize --> render_report

Run it from the project root::

    python -m src.analyzer sample_logs/dmesg_sample.log
    python -m src.analyzer sample_logs/dmesg_sample.log -o reports/out.md
    python -m src.analyzer my.private.log --fail-on-findings

Exit codes: 0 success, 1 failures found (only with ``--fail-on-findings``),
2 the log could not be read or the report could not be written.
"""

import argparse
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable, List, Optional, Sequence

from src.detectors import Finding, detect_failures
from src.parser import LogEntry
from src.reader import LogReadError, read_log_file
from src.report import ReportWriteError, render_report, write_report
from src.stats import Summary, summarize

EXIT_OK = 0
EXIT_FINDINGS = 1
EXIT_ERROR = 2


@dataclass(frozen=True)
class AnalysisResult:
    """Everything the analyzer learned about one log."""

    entries: List[LogEntry]
    findings: List[Finding]
    summary: Summary


def analyze_entries(entries: Iterable[LogEntry], top_n: int = 5) -> AnalysisResult:
    """Run detectors and statistics over already-parsed entries."""
    entry_list = list(entries)
    return AnalysisResult(
        entries=entry_list,
        findings=detect_failures(entry_list),
        summary=summarize(entry_list, top_n=top_n),
    )


def analyze_file(path: "str | Path", top_n: int = 5) -> AnalysisResult:
    """Read a log file and analyze it.

    Raises:
        LogReadError: If the file cannot be read.
    """
    return analyze_entries(read_log_file(path), top_n=top_n)


def _non_negative_int(text: str) -> int:
    """argparse type: an integer that is zero or greater."""
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a whole number") from None
    if value < 0:
        raise argparse.ArgumentTypeError("must be zero or greater")
    return value


def build_parser() -> argparse.ArgumentParser:
    """Create the command-line argument parser."""
    parser = argparse.ArgumentParser(
        prog="python -m src.analyzer",
        description="Analyze a Bluetooth-related Linux log (dmesg, journalctl, syslog).",
    )
    parser.add_argument("log_file", help="path to the log file to analyze")
    parser.add_argument(
        "-o", "--output", metavar="PATH",
        help="write the Markdown report to PATH instead of printing it",
    )
    parser.add_argument(
        "--top", type=_non_negative_int, default=5, metavar="N",
        help="number of repeated problems to list (default: 5)",
    )
    parser.add_argument(
        "--max-errors", type=_non_negative_int, default=10, metavar="N",
        help="number of first error entries to list (default: 10)",
    )
    parser.add_argument(
        "--no-redact", action="store_true",
        help="show MAC addresses instead of masking them (do not share the report)",
    )
    parser.add_argument(
        "--fail-on-findings", action="store_true",
        help="exit with status 1 if any known failure is detected (for scripts/CI)",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Command-line entry point. Returns the process exit code."""
    args = build_parser().parse_args(argv)

    try:
        result = analyze_file(args.log_file, top_n=args.top)
    except LogReadError as error:
        print(f"error: {error}", file=sys.stderr)
        return EXIT_ERROR

    report = render_report(
        result.entries,
        result.findings,
        result.summary,
        source_name=Path(args.log_file).name,
        redact=not args.no_redact,
        generated_at=datetime.now(),
        max_errors=args.max_errors,
    )

    if args.output:
        try:
            written = write_report(report, args.output)
        except ReportWriteError as error:
            print(f"error: {error}", file=sys.stderr)
            return EXIT_ERROR
        print(f"Report written to {written}")
    else:
        print(report, end="")

    if args.fail_on_findings and result.findings:
        return EXIT_FINDINGS
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
