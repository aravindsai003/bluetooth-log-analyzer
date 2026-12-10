"""Parse raw Linux log lines into structured entries.

This module turns one line of text, as printed by ``dmesg`` or ``journalctl``,
into a :class:`LogEntry` that the rest of the analyzer can work with.

Supported formats::

    [   12.883301] Bluetooth: hci0: command 0x0c03 tx timeout        (dmesg)
    [Tue Dec  9 06:40:01 2026] Bluetooth: Core ver 2.22              (dmesg -T)
    Dec 09 06:42:10 fedora bluetoothd[1234]: Failed to set mode      (journalctl)
    2026-12-09T06:42:10+0530 fedora bluetoothd[1234]: ...            (short-iso)

Lines that match none of these are kept (never silently dropped) with
``timestamp`` and ``source`` set to ``None``.
"""

import re
from dataclasses import dataclass
from enum import Enum
from typing import Iterable, Iterator, Optional


class Severity(Enum):
    """How serious a log message looks."""

    ERROR = "ERROR"
    WARNING = "WARNING"
    INFO = "INFO"


@dataclass(frozen=True)
class LogEntry:
    """One parsed log line.

    Attributes:
        raw: The original line, unchanged (minus the trailing newline).
        message: The human-readable text after the timestamp/host/source.
        severity: ERROR, WARNING or INFO, guessed from the message text.
        timestamp: Timestamp text exactly as it appeared, or None.
        source: Program or subsystem, e.g. ``bluetoothd`` or ``Bluetooth``.
        host: Host name (journalctl formats only), or None.
    """

    raw: str
    message: str
    severity: Severity
    timestamp: Optional[str] = None
    source: Optional[str] = None
    host: Optional[str] = None


# --- Line format patterns -------------------------------------------------
# Named groups (?P<name>...) let us read matches by name instead of position.

# dmesg: "[   12.883301] text"  or  "[Tue Dec  9 06:40:01 2026] text"
_DMESG_RE = re.compile(r"^\[\s*(?P<timestamp>[^\]]+?)\s*\]\s+(?P<message>.*)$")

# journalctl short-iso: "2026-12-09T06:42:10+0530 host prog[123]: text"
_JOURNAL_ISO_RE = re.compile(
    r"^(?P<timestamp>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:[.,]\d+)?"
    r"(?:Z|[+-]\d{2}:?\d{2})?)\s+"
    r"(?P<host>\S+)\s+"
    r"(?P<source>[^\s:\[]+)(?:\[\d+\])?:\s+"
    r"(?P<message>.*)$"
)

# journalctl short / classic syslog: "Dec 09 06:42:10 host prog[123]: text"
_JOURNAL_SHORT_RE = re.compile(
    r"^(?P<timestamp>[A-Z][a-z]{2}\s+\d{1,2}\s+\d{2}:\d{2}:\d{2})\s+"
    r"(?P<host>\S+)\s+"
    r"(?P<source>[^\s:\[]+)(?:\[\d+\])?:\s+"
    r"(?P<message>.*)$"
)

# dmesg messages usually start with "Subsystem: text", e.g. "Bluetooth: ...".
_SOURCE_PREFIX_RE = re.compile(r"^(?P<source>[A-Za-z][\w.\-/]*):\s+(?P<message>.+)$")

# Tried in order; the first pattern that matches wins.
_FORMAT_PATTERNS = (
    ("dmesg", _DMESG_RE),
    ("journal-iso", _JOURNAL_ISO_RE),
    ("journal-short", _JOURNAL_SHORT_RE),
)

# --- Severity rules --------------------------------------------------------
# Checked in order, so ERROR wins when a message contains both kinds of word.
# This is a keyword heuristic: "0 errors" would still be flagged as ERROR.
_SEVERITY_RULES = (
    (
        Severity.ERROR,
        re.compile(
            r"\b(?:error|errors|fail|fails|failed|failure|fatal|critical|panic|"
            r"timeout|timed out|refused|denied|unable|cannot)\b",
            re.IGNORECASE,
        ),
    ),
    (
        Severity.WARNING,
        re.compile(
            r"\b(?:warn|warning|warnings|deprecated|retry|retrying|unsupported)\b",
            re.IGNORECASE,
        ),
    ),
)


def detect_severity(message: str) -> Severity:
    """Guess the severity of a message from keywords in its text.

    Returns ERROR or WARNING if a matching keyword is found, otherwise INFO.
    """
    for severity, pattern in _SEVERITY_RULES:
        if pattern.search(message):
            return severity
    return Severity.INFO


def _split_source(text: str) -> tuple[Optional[str], str]:
    """Split ``"Bluetooth: hci0: ..."`` into ``("Bluetooth", "hci0: ...")``.

    If the text has no ``Name: `` prefix, returns ``(None, text)``.
    """
    match = _SOURCE_PREFIX_RE.match(text)
    if match is None:
        return None, text
    return match.group("source"), match.group("message")


def parse_line(line: str) -> Optional[LogEntry]:
    """Parse one raw log line.

    Args:
        line: A single line of log text (a trailing newline is fine).

    Returns:
        A :class:`LogEntry`, or ``None`` if the line is blank. Lines in an
        unknown format are returned with ``timestamp`` and ``source`` of
        ``None`` and the whole line as the message.
    """
    raw = line.rstrip("\r\n")
    if not raw.strip():
        return None

    text = raw.strip()
    for name, pattern in _FORMAT_PATTERNS:
        match = pattern.match(text)
        if match is None:
            continue

        fields = match.groupdict()
        message = fields["message"]
        source = fields.get("source")
        if name == "dmesg":
            source, message = _split_source(message)

        return LogEntry(
            raw=raw,
            message=message,
            severity=detect_severity(message),
            timestamp=fields["timestamp"],
            source=source,
            host=fields.get("host"),
        )

    return LogEntry(raw=raw, message=text, severity=detect_severity(text))


def parse_lines(lines: Iterable[str]) -> Iterator[LogEntry]:
    """Parse many lines lazily, skipping blank ones."""
    for line in lines:
        entry = parse_line(line)
        if entry is not None:
            yield entry
