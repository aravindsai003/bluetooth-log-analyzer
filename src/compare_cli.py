"""Command line: compare two Bluetooth logs (an older and a newer build).

    python -m src.compare_cli OLD.log NEW.log [--format text|json|markdown]
        [--baseline-label NAME] [--candidate-label NAME] [-o FILE] [--fail-on-regression]

Uses the same analysis as the web app (same limits and rules), so the result matches what the
Compare tab shows. Exit status: 0 = compared (and, with ``--fail-on-regression``, no error-level
regression), 1 = ``--fail-on-regression`` and the verdict is fail, 2 = usage or input error.
"""

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional, Sequence

from src.compare import compare_results, render_markdown
from src.config import ConfigError, Settings, load_configured_rules
from src.detectors import RuleConfigError
from src.service import UploadError, analyze_upload

EXIT_OK = 0
EXIT_REGRESSION = 1
EXIT_ERROR = 2


def _text_summary(comparison: dict) -> str:
    verdict, summary = comparison["verdict"], comparison["summary"]
    lines = [
        f"Verdict: {verdict['status'].upper()} ({verdict['outcome']})",
        f"{comparison['baseline']['label']}: {comparison['baseline']['total_entries']} entries"
        f"  ->  {comparison['candidate']['label']}: {comparison['candidate']['total_entries']} entries",
        f"New {summary['new']}, fixed {summary['fixed']}, still present {summary['still_present']} "
        f"(worse {summary['worse']}, better {summary['better']}, same {summary['same']})",
    ]
    lines += [f"  ! {reason}" for reason in verdict["reasons"]]
    lines.append("")
    for p in comparison["problems"]:
        before = p["baseline"]["count"] if p["baseline"] else 0
        after = p["candidate"]["count"] if p["candidate"] else 0
        change = "NEW" if p["status"] == "new" else "fixed" if p["status"] == "fixed" else p["trend"]
        lines.append(f"  {change:<8} {p['severity']:<8} {p['title']}  ({before}x -> {after}x)")
    lines += [f"  note: {w['message']}" for w in comparison["warnings"]]
    return "\n".join(lines) + "\n"


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m src.compare_cli",
        description="Compare an older (baseline) and a newer (candidate) Bluetooth log.",
    )
    parser.add_argument("baseline", help="log of the older build (N-1)")
    parser.add_argument("candidate", help="log of the newer build (N)")
    parser.add_argument("--format", choices=("text", "json", "markdown"), default="text")
    parser.add_argument("--baseline-label", default=None)
    parser.add_argument("--candidate-label", default=None)
    parser.add_argument("-o", "--output", default=None, help="write the result to this file")
    parser.add_argument("--fail-on-regression", action="store_true",
                        help="exit with status 1 when an error-level problem is new or worse")
    args = parser.parse_args(argv)

    try:
        settings = Settings.from_env()
        rules = load_configured_rules(settings)
        results: List[dict] = []
        for path in (args.baseline, args.candidate):
            data = Path(path).read_bytes()
            results.append(analyze_upload(data, Path(path).name, settings, rules).result)
        comparison = compare_results(
            results[0], results[1], args.baseline_label, args.candidate_label
        )
    except (OSError, UploadError, ConfigError, RuleConfigError) as exc:
        print(f"error: {getattr(exc, 'message', None) or exc}", file=sys.stderr)
        return EXIT_ERROR

    if args.format == "json":
        output = json.dumps(comparison, indent=2, ensure_ascii=False) + "\n"
    elif args.format == "markdown":
        output = render_markdown(comparison)
    else:
        output = _text_summary(comparison)
    try:
        if args.output:
            Path(args.output).write_text(output, encoding="utf-8")
        else:
            sys.stdout.write(output)
    except OSError as exc:
        print(f"error: cannot write the result: {exc.strerror or exc}", file=sys.stderr)
        return EXIT_ERROR
    if args.fail_on_regression and comparison["verdict"]["status"] == "fail":
        return EXIT_REGRESSION
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
