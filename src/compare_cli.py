"""Command line: compare two Bluetooth logs (an older and a newer build).

    python -m src.compare_cli OLD.log NEW.log [--format text|json|markdown]
        [--baseline-label NAME] [--candidate-label NAME] [-o FILE] [--fail-on-regression]

Uses the same analysis as the web app (same limits and rules), so the result matches what the
Compare tab shows. Exit status: 0 = compared (and, with ``--fail-on-regression``, no error-level
regression), 1 = ``--fail-on-regression`` and the verdict is fail, 2 = usage or input error.
"""

import argparse
import json
import os
import sys
import tempfile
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


def _read_limited(path: str, limit: int) -> bytes:
    """Read at most ``limit + 1`` bytes: one more than allowed is enough for the size check."""
    with open(path, "rb") as handle:
        return handle.read(limit + 1)


def _same_file(first: str, second: str) -> bool:
    try:
        return os.path.samefile(first, second)
    except OSError:  # one of them does not exist yet
        return os.path.abspath(first) == os.path.abspath(second)


def _write_atomically(path: str, text: str) -> None:
    """Write next to the target, then replace it, so a failure never leaves a cut-off report."""
    directory = os.path.dirname(os.path.abspath(path))
    handle = tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=directory, prefix=".compare-", suffix=".tmp", delete=False)
    try:
        with handle:
            handle.write(text)
        os.replace(handle.name, path)
    except BaseException:
        try:
            os.unlink(handle.name)
        except OSError:
            pass
        raise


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

    if args.output and any(_same_file(args.output, path) for path in (args.baseline, args.candidate)):
        print("error: the output file is one of the input logs; choose another name",
              file=sys.stderr)
        return EXIT_ERROR
    try:
        settings = Settings.from_env()
        rules = load_configured_rules(settings)
        results: List[dict] = []
        for path in (args.baseline, args.candidate):
            data = _read_limited(path, settings.max_upload_bytes)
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
            _write_atomically(args.output, output)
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
