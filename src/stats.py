"""Summary statistics over parsed log entries."""

import re
from collections import Counter
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Tuple

from src.parser import LogEntry, Severity
from src.privacy import redact_macs

# Numbers that change between otherwise identical messages are replaced so
# repeated problems group together.
_HEX_RE = re.compile(r"\b0x[0-9a-fA-F]+\b")
_NUMBER_RE = re.compile(r"\b\d+\b")

UNKNOWN_SOURCE = "(unknown)"


@dataclass(frozen=True)
class ProblemCount:
    """A repeated ERROR or WARNING message and how often it occurred."""

    message: str
    severity: Severity
    count: int


@dataclass(frozen=True)
class Summary:
    """Aggregate numbers for a set of log entries.

    Attributes:
        total: Number of entries.
        by_severity: Count for every severity (zero when absent).
        by_source: Entries per source, most common first.
        top_problems: Most repeated ERROR/WARNING messages, most common first.
        first_timestamp: Timestamp text of the first entry that has one.
        last_timestamp: Timestamp text of the last entry that has one.
    """

    total: int
    by_severity: Dict[Severity, int]
    by_source: Dict[str, int]
    top_problems: List[ProblemCount]
    first_timestamp: Optional[str]
    last_timestamp: Optional[str]


def normalize_message(message: str) -> str:
    """Make messages that differ only in numbers or addresses comparable.

    ``"hci0: command 0x0c03 tx timeout"`` and
    ``"hci0: command 0x1005 tx timeout"`` both become
    ``"hci0: command <HEX> tx timeout"``. The ``0`` in ``hci0`` is kept
    because it is part of a word.
    """
    text = redact_macs(message)
    text = _HEX_RE.sub("<HEX>", text)
    return _NUMBER_RE.sub("<N>", text)


def summarize(entries: Iterable[LogEntry], top_n: int = 5) -> Summary:
    """Compute a :class:`Summary`.

    Args:
        entries: Parsed log entries.
        top_n: How many repeated problem messages to keep (0 keeps none).

    Raises:
        ValueError: If ``top_n`` is negative.
    """
    if top_n < 0:
        raise ValueError("top_n must be zero or greater")

    entry_list = list(entries)
    severity_counts = Counter(e.severity for e in entry_list)
    source_counts = Counter(e.source or UNKNOWN_SOURCE for e in entry_list)

    problem_counts: Counter[Tuple[str, Severity]] = Counter(
        (normalize_message(e.message), e.severity)
        for e in entry_list
        if e.severity in (Severity.ERROR, Severity.WARNING)
    )
    # Most common first; ties broken by message text so output is stable.
    ranked = sorted(problem_counts.items(), key=lambda item: (-item[1], item[0][0]))
    top_problems = [
        ProblemCount(message=msg, severity=sev, count=count)
        for (msg, sev), count in ranked[:top_n]
    ]

    timestamps = [e.timestamp for e in entry_list if e.timestamp is not None]

    return Summary(
        total=len(entry_list),
        by_severity={sev: severity_counts.get(sev, 0) for sev in Severity},
        by_source=dict(source_counts.most_common()),
        top_problems=top_problems,
        first_timestamp=timestamps[0] if timestamps else None,
        last_timestamp=timestamps[-1] if timestamps else None,
    )
