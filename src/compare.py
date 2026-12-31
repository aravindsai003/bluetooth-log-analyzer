"""Compare two analysis results: an older build (baseline) against a newer one (candidate).

The question this answers is the one a tester asks after every build: which known problems are
new, which went away, and which are still there (and are they worse or better)?

It works on the *result dictionaries* that the analysis already produces (the same JSON the API
returns), so it needs nothing else: not the uploaded logs, not a web framework, not the storage.
The API, the command line and the tests all call :func:`compare_results`.

How a problem is matched: by the name of the detection rule (``hci_command_timeout``). Only
problems the built-in rules (or a custom rules file) know about are compared. Error lines that
no rule matches are not compared line by line; they are only counted (``unmatched_errors``) so a
tester can see when the newer build has more of them.

Counts are raw counts of matching log lines, so they depend on how long each log is. The result
therefore also carries the rate per 1,000 entries and warns when the two logs differ a lot in size.
"""

import re
import unicodedata
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional, Tuple

from src.privacy import redact_macs

SCHEMA_VERSION = "1.0"

# Status of one problem, comparing candidate against baseline.
STATUS_NEW = "new"                    # only in the candidate: a regression
STATUS_FIXED = "fixed"                # only in the baseline: gone in the candidate
STATUS_STILL_PRESENT = "still_present"

# Trend of a problem that is in both builds (null otherwise).
TREND_WORSE = "worse"                 # more matching lines than before
TREND_BETTER = "better"
TREND_SAME = "same"

# Overall outcome (what changed) and verdict status (does it fail the policy).
OUTCOME_REGRESSED = "regressed"       # something new or worse, nothing better
OUTCOME_IMPROVED = "improved"         # something fixed or better, nothing worse
OUTCOME_MIXED = "mixed"               # both
OUTCOME_UNCHANGED = "unchanged"
VERDICT_PASS = "pass"
VERDICT_FAIL = "fail"

WARN_IDENTICAL = "identical_logs"
WARN_SIZE = "different_log_sizes"
WARN_ORDER = "candidate_looks_older"
WARN_REDACTION = "redaction_differs"
WARN_UNMATCHED = "more_unmatched_errors"
WARN_KERNEL_UNKNOWN = "kernel_version_unknown"
WARN_KERNEL_SAME = "same_kernel_version"
WARN_KERNEL_OLDER = "candidate_kernel_older"

SEVERITIES = ("ERROR", "WARNING", "INFO")

# The two logs count as "different in size" above this ratio of entry counts.
SIZE_RATIO_WARNING = 3.0
LABEL_MAX_LENGTH = 60
DEFAULT_BASELINE_LABEL = "Baseline (N-1)"
DEFAULT_CANDIDATE_LABEL = "Candidate (N)"
MAX_MESSAGE_CHARS = 300

_UNSAFE_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})
_SEVERITY_RANK = {"ERROR": 0, "WARNING": 1}
_ISO_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})(\.\d+)?(Z|[+-]\d{2}:?\d{2})?$"
)


def sanitize_label(raw: Optional[str], default: str) -> str:
    """Make a user-supplied build label safe to show and to put in a report.

    Removes control, format and invisible characters (including the right-to-left override that
    can make a name look like another one), masks MAC addresses, collapses white space and limits
    the length. Falls back to ``default`` if nothing usable is left.
    """
    text = "".join(ch for ch in (raw or "")[:4 * LABEL_MAX_LENGTH] if unicodedata.category(ch) not in _UNSAFE_CATEGORIES)
    text = " ".join(redact_macs(text).split())[:LABEL_MAX_LENGTH].strip()
    return text or default


def comparison_filename(baseline_id: str, candidate_id: str) -> str:
    """File name of the comparison report (``bluetooth-compare-<8>-<8>.md``)."""
    return f"bluetooth-compare-{baseline_id[:8]}-{candidate_id[:8]}.md"


def _count(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _severity_counts(result: Mapping[str, Any]) -> Dict[str, int]:
    raw = result.get("severity_counts") or {}
    return {severity: _count(raw.get(severity)) for severity in SEVERITIES}


def _per_1000(count: int, total_entries: int) -> Optional[float]:
    return round(count * 1000 / total_entries, 2) if total_entries > 0 else None


def _parse_time(value: Any) -> Optional[datetime]:
    """An ISO-8601 time as an aware UTC datetime; None for anything else (uptime seconds, text)."""
    if not isinstance(value, str):
        return None
    match = _ISO_RE.match(value.strip())
    if not match:
        return None
    day, clock, fraction, zone = match.groups()
    if zone is None:  # no time zone: two machines' wall clocks cannot be ordered
        return None
    if zone == "Z":
        zone = "+00:00"
    elif ":" not in zone:
        zone = zone[:3] + ":" + zone[3:]
    try:
        parsed = datetime.fromisoformat(f"{day}T{clock}{fraction or ''}{zone}")
    except ValueError:
        return None
    return parsed.astimezone(timezone.utc)


_KERNEL_SAFE = re.compile(r"^[A-Za-z0-9._+~:-]{1,80}$")
_KERNEL_NUMBERS = re.compile(r"^(\d+)\.(\d+)(?:\.(\d+))?")


def _kernel_of(result: Mapping[str, Any]) -> Optional[str]:
    """The kernel version of an analysis, or None when it has none (or an odd value)."""
    value = result.get("kernel_version")
    return value if isinstance(value, str) and _KERNEL_SAFE.match(value) else None


def _kernel_numbers(version: Optional[str]):
    """``6.11.4-300.fc41`` -> (6, 11, 4). Only the leading numbers are ordered, never the rest."""
    found = _KERNEL_NUMBERS.match(version or "")
    return tuple(int(part or 0) for part in found.groups()) if found else None


def _side(result: Mapping[str, Any], label: str) -> Dict[str, Any]:
    span = result.get("time_span") if isinstance(result.get("time_span"), Mapping) else {}
    return {
        "analysis_id": result.get("analysis_id"),
        "label": label,
        "source": result.get("source"),
        "generated_at": result.get("generated_at"),
        "total_entries": _count(result.get("total_entries")),
        "severity_counts": _severity_counts(result),
        "finding_count": len(result.get("findings") or []),
        "time_span": {"first": span.get("first"), "last": span.get("last")},
        "kernel_version": _kernel_of(result),
        "redacted": bool(result.get("redacted")),
    }


def _finding_side(finding: Optional[Mapping[str, Any]], total_entries: int) -> Optional[Dict[str, Any]]:
    if finding is None:
        return None
    count = _count(finding.get("count"))
    return {
        "count": count,
        "per_1000": _per_1000(count, total_entries),
        "first_seen": _entry(finding.get("first_seen")),
        "last_seen": _entry(finding.get("last_seen")),
    }


def _entry(raw: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, Mapping):
        return None
    return {
        "timestamp": raw.get("timestamp"),
        "source": raw.get("source"),
        "message": str(raw.get("message") or "")[:MAX_MESSAGE_CHARS],
    }


def _index(result: Mapping[str, Any]) -> Dict[str, Mapping[str, Any]]:
    return {
        finding["rule"]: finding
        for finding in (result.get("findings") or [])
        if isinstance(finding, Mapping) and isinstance(finding.get("rule"), str)
    }


def _problem(
    rule: str,
    before: Optional[Mapping[str, Any]],
    after: Optional[Mapping[str, Any]],
    baseline_entries: int,
    candidate_entries: int,
) -> Dict[str, Any]:
    meta = after if after is not None else before
    before_count = _count(before.get("count")) if before is not None else 0
    after_count = _count(after.get("count")) if after is not None else 0
    if before is None:
        status, trend = STATUS_NEW, None
    elif after is None:
        status, trend = STATUS_FIXED, None
    else:
        status = STATUS_STILL_PRESENT
        trend = (
            TREND_WORSE if after_count > before_count
            else TREND_BETTER if after_count < before_count
            else TREND_SAME
        )
    return {
        "rule": rule,
        "title": str(meta.get("title") or rule),
        "category": str(meta.get("category") or "other"),
        "severity": str(meta.get("severity") or "INFO"),
        "advice": str(meta.get("advice") or ""),
        "status": status,
        "trend": trend,
        "delta": after_count - before_count,
        "baseline": _finding_side(before, baseline_entries),
        "candidate": _finding_side(after, candidate_entries),
    }


def _order_key(problem: Mapping[str, Any]) -> Tuple[int, int, int, str]:
    """Regressions first (new, then worse), then unchanged, better and fixed; errors before warnings."""
    if problem["status"] == STATUS_NEW:
        group = 0
    elif problem["status"] == STATUS_FIXED:
        group = 4
    else:
        group = {TREND_WORSE: 1, TREND_SAME: 2, TREND_BETTER: 3}[problem["trend"]]
    side = problem["candidate"] or problem["baseline"]
    return (group, _SEVERITY_RANK.get(problem["severity"], 2), -side["count"], problem["rule"])


def _is_regression(problem: Mapping[str, Any]) -> bool:
    return problem["status"] == STATUS_NEW or problem["trend"] == TREND_WORSE


def _is_improvement(problem: Mapping[str, Any]) -> bool:
    return problem["status"] == STATUS_FIXED or problem["trend"] == TREND_BETTER


def _outcome(problems: List[Mapping[str, Any]]) -> str:
    worse = any(_is_regression(p) for p in problems)
    better = any(_is_improvement(p) for p in problems)
    if worse and better:
        return OUTCOME_MIXED
    if worse:
        return OUTCOME_REGRESSED
    if better:
        return OUTCOME_IMPROVED
    return OUTCOME_UNCHANGED


def _verdict(problems: List[Mapping[str, Any]]) -> Dict[str, Any]:
    """Fail when an error-level problem is new or got worse; warnings alone never fail."""
    reasons = []
    for problem in problems:
        if problem["severity"] != "ERROR":
            continue
        if problem["status"] == STATUS_NEW:
            reasons.append(
                f"New error-level problem: {problem['title']} ({problem['candidate']['count']}x)"
            )
        elif problem["trend"] == TREND_WORSE:
            reasons.append(
                f"Error-level problem got worse: {problem['title']} "
                f"(from {problem['baseline']['count']}x to {problem['candidate']['count']}x)"
            )
    return {
        "status": VERDICT_FAIL if reasons else VERDICT_PASS,
        "outcome": _outcome(problems),
        "reasons": reasons,
    }


def _categories(problems: List[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """One row per Bluetooth area (hci, firmware, pairing ...), regressions first."""
    rows: Dict[str, Dict[str, Any]] = {}
    for problem in problems:
        row = rows.setdefault(problem["category"], {
            "category": problem["category"], "new": 0, "fixed": 0, "still_present": 0,
            "baseline_count": 0, "candidate_count": 0, "_problems": [],
        })
        row[problem["status"]] += 1
        row["baseline_count"] += problem["baseline"]["count"] if problem["baseline"] else 0
        row["candidate_count"] += problem["candidate"]["count"] if problem["candidate"] else 0
        row["_problems"].append(problem)
    out = []
    for row in rows.values():
        row["outcome"] = _outcome(row.pop("_problems"))
        out.append(row)
    rank = {OUTCOME_REGRESSED: 0, OUTCOME_MIXED: 1, OUTCOME_UNCHANGED: 2, OUTCOME_IMPROVED: 3}
    return sorted(out, key=lambda r: (rank[r["outcome"]], r["category"]))


def _unmatched_errors(result: Mapping[str, Any]) -> Optional[int]:
    """Error lines that no rule matched; None when the result does not carry every error line.

    A stored result keeps at most ``max_result_entries`` entries, errors first. If some error lines
    were left out, the count would be too low, so it is reported as unknown rather than wrong.
    """
    entries = result.get("entries")
    if not isinstance(entries, list):
        return None
    errors = [e for e in entries if isinstance(e, Mapping) and e.get("severity") == "ERROR"]
    if len(errors) != _severity_counts(result)["ERROR"]:
        return None
    return sum(1 for e in errors if not e.get("rules"))


def _complete_entries(result: Mapping[str, Any]) -> Optional[List[Mapping[str, Any]]]:
    """The entries of a result when it carries every one of them, otherwise None."""
    entries = result.get("entries")
    if not isinstance(entries, list) or result.get("entries_truncated"):
        return None
    return [e for e in entries if isinstance(e, Mapping)]


def _same_lines(baseline: Mapping[str, Any], candidate: Mapping[str, Any]) -> bool:
    """False only when both results carry all their entries and the lines differ.

    Timestamps are left out (two runs never share them); severity, source and message count.
    When the entries are not available the summaries have to decide, so this answers True.
    """
    first, second = _complete_entries(baseline), _complete_entries(candidate)
    if first is None or second is None:
        return True

    def key(entries):
        return [(e.get("severity"), e.get("source"), e.get("message")) for e in entries]

    return key(first) == key(second)


def _time_range(result: Mapping[str, Any], side: Mapping[str, Any]):
    """Earliest and latest time-zone-aware timestamp of a log, or None when unknown.

    ``time_span`` holds the first and last line *as read*, which is not the earliest and latest
    when a log is out of order, so every entry is used when they are all available.
    """
    stamps = [t for t in (_parse_time(e.get("timestamp")) for e in _complete_entries(result) or [])
              if t is not None]
    if not stamps:
        stamps = [t for t in (_parse_time(side["time_span"]["first"]),
                              _parse_time(side["time_span"]["last"])) if t is not None]
    return (min(stamps), max(stamps)) if stamps else None


def _kernel_notes(before: Optional[str], after: Optional[str]) -> List[Dict[str, str]]:
    """Warnings from the kernel versions of the two logs (see WARN_KERNEL_*)."""
    if before is None or after is None:
        missing = ("both logs" if before is None and after is None
                   else "the baseline log" if before is None else "the candidate log")
        return [{
            "code": WARN_KERNEL_UNKNOWN,
            "message": (
                f"The kernel version was not found in {missing} (it is printed at the start of "
                "boot, and dmesg loses it when its buffer wraps), so the order of the builds "
                "cannot be confirmed from it. Use journalctl -k -b for the full boot."
            ),
        }]
    if before == after:
        return [{
            "code": WARN_KERNEL_SAME,
            "message": (f"Both logs report kernel {before}. They may come from the same build, "
                        "or from builds that differ only outside the kernel."),
        }]
    old, new = _kernel_numbers(before), _kernel_numbers(after)
    if old is not None and new is not None and new < old:
        return [{
            "code": WARN_KERNEL_OLDER,
            "message": (f"The candidate's kernel ({after}) is older than the baseline's ({before}). "
                        "Check that the two are not swapped."),
        }]
    return []


def _warnings(
    baseline: Mapping[str, Any],
    candidate: Mapping[str, Any],
    problems: List[Mapping[str, Any]],
    unmatched: Mapping[str, Optional[int]],
    baseline_result: Mapping[str, Any],
    candidate_result: Mapping[str, Any],
) -> List[Dict[str, str]]:
    notes: List[Dict[str, str]] = []
    nothing_differs = all(p["status"] == STATUS_STILL_PRESENT and p["trend"] == TREND_SAME
                          for p in problems)
    if (nothing_differs and baseline["total_entries"] == candidate["total_entries"]
            and baseline["severity_counts"] == candidate["severity_counts"]
            and _same_lines(baseline_result, candidate_result)):
        notes.append({
            "code": WARN_IDENTICAL,
            "message": "The two analyses look identical. Check that you picked two different builds.",
        })
    low, high = sorted((baseline["total_entries"], candidate["total_entries"]))
    if low > 0 and high / low > SIZE_RATIO_WARNING:
        notes.append({
            "code": WARN_SIZE,
            "message": (
                f"The logs differ a lot in size ({baseline['total_entries']} and "
                f"{candidate['total_entries']} entries), so raw counts are not directly "
                "comparable. Use the rate per 1,000 entries, or compare logs from the same test."
            ),
        })
    base_range = _time_range(baseline_result, baseline)
    cand_range = _time_range(candidate_result, candidate)
    if base_range is not None and cand_range is not None and cand_range[1] < base_range[0]:
        notes.append({
            "code": WARN_ORDER,
            "message": "The candidate log is entirely older than the baseline log. "
                       "Check that the two are not swapped.",
        })
    notes.extend(_kernel_notes(baseline["kernel_version"], candidate["kernel_version"]))
    if baseline["redacted"] != candidate["redacted"]:
        notes.append({
            "code": WARN_REDACTION,
            "message": "One analysis masks MAC addresses and the other does not. "
                       "The counts are not affected, but the example lines differ.",
        })
    before, after = unmatched["baseline"], unmatched["candidate"]
    if before is not None and after is not None and after > before:
        notes.append({
            "code": WARN_UNMATCHED,
            "message": (
                f"The candidate has more error lines that no known rule matches ({before} before, "
                f"{after} now). Read them in the candidate's log entries: they may be a new problem "
                "this tool does not detect yet."
            ),
        })
    return notes


def compare_results(
    baseline: Mapping[str, Any],
    candidate: Mapping[str, Any],
    baseline_label: Optional[str] = None,
    candidate_label: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Compare a baseline analysis result with a candidate analysis result.

    Neither input is changed. Both are the result dictionaries of
    :func:`src.service.analyze_upload` (the API's analysis JSON).

    Args:
        baseline: The older build (N-1).
        candidate: The newer build (N).
        baseline_label: Name to show for the baseline (sanitised); default ``Baseline (N-1)``.
        candidate_label: Name to show for the candidate (sanitised); default ``Candidate (N)``.
        now: Time to record as ``generated_at`` (UTC); defaults to the current time. For tests.

    Returns:
        The comparison, as documented in ``docs/api-contract.md`` (section "Comparing two builds").
    """
    when = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    base = _side(baseline, sanitize_label(baseline_label, DEFAULT_BASELINE_LABEL))
    cand = _side(candidate, sanitize_label(candidate_label, DEFAULT_CANDIDATE_LABEL))

    before, after = _index(baseline), _index(candidate)
    problems = sorted(
        (
            _problem(rule, before.get(rule), after.get(rule),
                     base["total_entries"], cand["total_entries"])
            for rule in set(before) | set(after)
        ),
        key=_order_key,
    )

    unmatched = {"baseline": _unmatched_errors(baseline), "candidate": _unmatched_errors(candidate)}
    low, high = sorted((base["total_entries"], cand["total_entries"]))
    ratio = round(high / low, 2) if low > 0 else None
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": when.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "baseline": base,
        "candidate": cand,
        "verdict": _verdict(problems),
        "summary": {
            "new": sum(p["status"] == STATUS_NEW for p in problems),
            "fixed": sum(p["status"] == STATUS_FIXED for p in problems),
            "still_present": sum(p["status"] == STATUS_STILL_PRESENT for p in problems),
            "worse": sum(p["trend"] == TREND_WORSE for p in problems),
            "better": sum(p["trend"] == TREND_BETTER for p in problems),
            "same": sum(p["trend"] == TREND_SAME for p in problems),
        },
        "problems": problems,
        "categories": _categories(problems),
        "severity_counts": {
            severity: {
                "baseline": base["severity_counts"][severity],
                "candidate": cand["severity_counts"][severity],
                "delta": cand["severity_counts"][severity] - base["severity_counts"][severity],
            }
            for severity in SEVERITIES
        },
        "log_size": {
            "baseline_entries": base["total_entries"],
            "candidate_entries": cand["total_entries"],
            "ratio": ratio,
            "comparable": ratio is not None and ratio <= SIZE_RATIO_WARNING,
        },
        "unmatched_errors": unmatched,
        "warnings": _warnings(base, cand, problems, unmatched, baseline, candidate),
    }


# --- Markdown report ---------------------------------------------------------------------------


def _text(value: Any) -> str:
    """Plain text made safe inside a Markdown table cell: no pipes, line breaks or HTML."""
    text = " ".join(str(value).split())
    return (text.replace("\\", "\\\\").replace("|", "\\|").replace("<", "&lt;")
            .replace(">", "&gt;").replace("*", "\\*").replace("_", "\\_").replace("`", "'")
            .replace("[", "\\[").replace("]", "\\]"))


def _code(value: Any) -> str:
    """Text inside backticks on one line (a backtick would end it; a pipe would end a cell)."""
    return "`" + " ".join(str(value).split()).replace("`", "'").replace("|", "\\|") + "`"


def _side_cell(side: Optional[Mapping[str, Any]]) -> str:
    if side is None:
        return "-"
    rate = side["per_1000"]
    return f"{side['count']}x" + (f" ({rate} per 1,000)" if rate is not None else "")


def _change(problem: Mapping[str, Any]) -> str:
    status, trend = problem["status"], problem["trend"]
    if status == STATUS_NEW:
        return "NEW"
    if status == STATUS_FIXED:
        return "fixed"
    sign = f"{problem['delta']:+d}" if problem["delta"] else "0"
    return f"{trend} ({sign})"


def _entry_line(entry: Optional[Mapping[str, Any]]) -> str:
    if not entry:
        return "-"
    parts = []
    if entry.get("timestamp"):
        parts.append(f"[{entry['timestamp']}]")
    parts.append((f"{entry['source']}: " if entry.get("source") else "") + str(entry["message"]))
    return _code(" ".join(parts))


def render_markdown(comparison: Mapping[str, Any]) -> str:
    """Render a comparison as a Markdown report that is safe to paste into a ticket."""
    base, cand = comparison["baseline"], comparison["candidate"]
    verdict, summary = comparison["verdict"], comparison["summary"]
    problems = comparison["problems"]
    lines = [
        "# Bluetooth regression comparison",
        "",
        f"Generated: {comparison['generated_at']} | format {comparison['schema_version']}",
        "",
        f"## Verdict: {verdict['status'].upper()} ({verdict['outcome']})",
        "",
    ]
    if verdict["reasons"]:
        lines += [f"- {_text(reason)}" for reason in verdict["reasons"]]
    else:
        lines.append("No error-level problem is new or worse in the candidate.")
    lines += ["", "| | Baseline | Candidate |", "|---|---|---|"]
    lines.append(f"| Build | {_code(base['label'])} | {_code(cand['label'])} |")
    lines.append(f"| Log file | {_code(base['source'] or '-')} | {_code(cand['source'] or '-')} |")
    lines.append(f"| Kernel | {_code(base.get('kernel_version') or 'not found')} | "
                 f"{_code(cand.get('kernel_version') or 'not found')} |")
    lines.append(f"| Entries | {base['total_entries']} | {cand['total_entries']} |")
    for severity in SEVERITIES:
        row = comparison["severity_counts"][severity]
        lines.append(f"| {severity.title()} lines | {row['baseline']} | {row['candidate']} |")
    lines.append(f"| Known problems | {base['finding_count']} | {cand['finding_count']} |")
    lines += [
        "",
        "## Summary",
        "",
        "| New | Fixed | Still present | Worse | Better | Same |",
        "|---|---|---|---|---|---|",
        f"| {summary['new']} | {summary['fixed']} | {summary['still_present']} | "
        f"{summary['worse']} | {summary['better']} | {summary['same']} |",
        "",
        "## Problems",
        "",
    ]
    if problems:
        lines += [
            "Regressions first. Counts are matching log lines; the rate per 1,000 entries "
            "allows for logs of different length.",
            "",
            "| Change | Problem | Severity | Area | Baseline | Candidate |",
            "|---|---|---|---|---|---|",
        ]
        for p in problems:
            lines.append(
                f"| {_change(p)} | {_text(p['title'])} | {p['severity']} | {_text(p['category'])} "
                f"| {_side_cell(p['baseline'])} | {_side_cell(p['candidate'])} |"
            )
        shown = [p for p in problems if _is_regression(p)]
        if shown:
            lines += ["", "### Example lines for new or worse problems", ""]
            for p in shown[:10]:
                lines.append(f"- **{_text(p['title'])}**: first seen {_entry_line(p['candidate']['first_seen'])}")
                if p["advice"]:
                    lines.append(f"  - First step: {_text(p['advice'])}")
    else:
        lines.append("Neither log contains a problem that a known rule detects.")
    lines += ["", "## Areas", ""]
    if comparison["categories"]:
        lines += ["| Area | Outcome | New | Fixed | Still present | Baseline | Candidate |",
                  "|---|---|---|---|---|---|---|"]
        for c in comparison["categories"]:
            lines.append(
                f"| {_text(c['category'])} | {c['outcome']} | {c['new']} | {c['fixed']} | "
                f"{c['still_present']} | {c['baseline_count']}x | {c['candidate_count']}x |"
            )
    else:
        lines.append("No area has a known problem.")
    unmatched = comparison["unmatched_errors"]
    lines += [
        "",
        "## Error lines no rule matched",
        "",
        f"Baseline: {'unknown' if unmatched['baseline'] is None else unmatched['baseline']}. "
        f"Candidate: {'unknown' if unmatched['candidate'] is None else unmatched['candidate']}.",
    ]
    if comparison["warnings"]:
        lines += ["", "## Notes", ""] + [f"- {_text(w['message'])}" for w in comparison["warnings"]]
    lines += [
        "",
        "## Limits",
        "",
        "- Only problems that a detection rule knows are compared, by rule name.",
        "- Counts are matching log lines. They depend on how long each log is and on what the "
        "test did, so compare logs from the same test where you can.",
        "",
    ]
    return "\n".join(lines)
