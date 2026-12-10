"""Coordinate the analysis pipeline and provide the command-line interface.

Pipeline::

    log file / journalctl / dmesg --> parse --> detect_failures --> summarize
                                                     --> render_report

Run it from the project root::

    python -m src.analyzer sample_logs/dmesg_sample.log
    python -m src.analyzer sample_logs/dmesg_sample.log -o reports/out.md
    python -m src.analyzer my.private.log --fail-on-findings
    python -m src.analyzer --journal --since "1 hour ago"
    sudo python -m src.analyzer --dmesg

Exit codes: 0 success, 1 failures found (only with ``--fail-on-findings``),
2 the log could not be read/collected or the report could not be written.
"""

import argparse
import json
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Tuple

from src.collector import CollectorError, DEFAULT_UNIT, collect_dmesg, collect_journal
from src.detectors import (
    DEFAULT_RULES,
    Finding,
    Rule,
    RuleConfigError,
    detect_failures,
    load_rules_file,
    rules_to_dicts,
)
from src.parser import LogEntry, parse_lines
from src.reader import LogReadError, read_log_file
from src.report import ReportWriteError, render_json, render_report, write_report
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


def analyze_entries(
    entries: Iterable[LogEntry],
    top_n: int = 5,
    rules: Optional[Sequence[Rule]] = None,
) -> AnalysisResult:
    """Run detectors and statistics over already-parsed entries.

    ``rules`` defaults to the built-in rules.
    """
    entry_list = list(entries)
    return AnalysisResult(
        entries=entry_list,
        findings=detect_failures(entry_list, rules=rules),
        summary=summarize(entry_list, top_n=top_n),
    )


def analyze_file(
    path: "str | Path",
    top_n: int = 5,
    rules: Optional[Sequence[Rule]] = None,
) -> AnalysisResult:
    """Read a log file and analyze it.

    Raises:
        LogReadError: If the file cannot be read.
    """
    return analyze_entries(read_log_file(path), top_n=top_n, rules=rules)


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
    parser.add_argument(
        "log_file", nargs="?",
        help="path to a log file to analyze (omit when using --journal or --dmesg)",
    )
    parser.add_argument(
        "--journal", action="store_true",
        help="collect the Bluetooth service log live with journalctl",
    )
    parser.add_argument(
        "--dmesg", action="store_true",
        help="collect Bluetooth kernel messages live with dmesg (usually needs sudo)",
    )
    parser.add_argument(
        "--unit", metavar="NAME",
        help=f"systemd unit for --journal (default: {DEFAULT_UNIT})",
    )
    parser.add_argument(
        "--since", metavar="TIME",
        help='start time for --journal, e.g. "today" or "1 hour ago"',
    )
    parser.add_argument(
        "-o", "--output", metavar="PATH",
        help="write the report to PATH instead of printing it",
    )
    parser.add_argument(
        "--format", choices=("markdown", "json"), default="markdown",
        help="report format (default: markdown)",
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
    parser.add_argument(
        "--rules", metavar="FILE",
        help="JSON file of detection rules to use instead of the built-in rules",
    )
    parser.add_argument(
        "--dump-rules", action="store_true",
        help="print the built-in rules as JSON (a starting point for --rules) and exit",
    )
    return parser


def _load_entries(args: argparse.Namespace) -> Tuple[List[LogEntry], str]:
    """Get entries and a source label from a file, journalctl or dmesg.

    Raises:
        LogReadError: The file could not be read.
        CollectorError: The live collection failed.
    """
    if args.journal:
        unit = args.unit or DEFAULT_UNIT
        lines = collect_journal(unit=unit, since=args.since)
        return list(parse_lines(lines)), f"journalctl -u {unit}"
    if args.dmesg:
        return list(parse_lines(collect_dmesg())), "dmesg (Bluetooth lines)"
    return read_log_file(args.log_file), Path(args.log_file).name


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Command-line entry point. Returns the process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.dump_rules:
        print(json.dumps({"rules": rules_to_dicts(DEFAULT_RULES)}, indent=2))
        return EXIT_OK

    chosen = sum([bool(args.log_file), args.journal, args.dmesg])
    if chosen != 1:
        parser.error("choose exactly one source: a log file, --journal or --dmesg")
    if (args.unit or args.since) and not args.journal:
        parser.error("--unit and --since can only be used with --journal")

    try:
        rules = load_rules_file(args.rules) if args.rules else None
        entries, source_name = _load_entries(args)
    except (LogReadError, CollectorError, RuleConfigError) as error:
        print(f"error: {error}", file=sys.stderr)
        return EXIT_ERROR

    result = analyze_entries(entries, top_n=args.top, rules=rules)
    render = render_json if args.format == "json" else render_report
    report = render(
        result.entries,
        result.findings,
        result.summary,
        source_name=source_name,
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
