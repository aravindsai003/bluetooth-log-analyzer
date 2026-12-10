"""Parse raw Linux log lines into structured entries.

This module turns one line of text, as printed by ``dmesg`` or ``journalctl``,
into a :class:`LogEntry` that the rest of the analyzer can work with.

Supported formats::

    [   12.883301] Bluetooth: hci0: command 0x0c03 tx timeout        (dmesg)
    [Tue Dec  9 06:40:01 2026] Bluetooth: Core ver 2.22              (dmesg -T)
    Dec 09 06:42:10 fedora bluetoothd[1234]: Failed to set mode      (journalctl)
    2026-12-09T06:42:10+0530 fedora bluetoothd[1234]: ...            (short-iso)
    kern  :err   : [   12.883301] Bluetooth: hci0: ...                (dmesg -x)
    <3>[   12.883301] Bluetooth: hci0: ...                             (dmesg -r)
    {"PRIORITY":"3","MESSAGE":"...","SYSLOG_IDENTIFIER":"bluetoothd"}  (journalctl -o json)

Severity: when the line carries a real priority (the last three formats), that
priority decides it: levels 0-3 (emerg, alert, crit, err) are ERROR, 4 (warn)
is WARNING, 5-7 (notice, info, debug) are INFO. Otherwise the message text is
searched for keywords as a fallback.

Lines that match none of these are kept (never silently dropped) with
``timestamp`` and ``source`` set to ``None``.
"""

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Iterable, Iterator, Optional, Tuple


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
    This is only the fallback for lines without a real priority.
    """
    for severity, pattern in _SEVERITY_RULES:
        if pattern.search(message):
            return severity
    return Severity.INFO


# --- Structured priority ----------------------------------------------------
# The kernel and syslog/journald use numeric levels 0 (most severe) to 7.

_LEVEL_NUMBERS = {
    "emerg": 0, "alert": 1, "crit": 2, "err": 3,
    "warn": 4, "notice": 5, "info": 6, "debug": 7,
}

# dmesg -r (raw): "<6>[ 3.5] msg". A syslog PRI is facility * 8 + level,
# so the level is the lowest three bits.
_RAW_PRIORITY_RE = re.compile(r"^<(?P<pri>\d{1,3})>")

# dmesg -x (--decode): "kern  :err   : [ 3.5] msg"
_DECODED_PRIORITY_RE = re.compile(
    r"^(?:kern|user|mail|daemon|auth|syslog|lpr|news)\s*:"
    r"(?P<level>emerg|alert|crit|err|warn|notice|info|debug)\s*:\s*"
)


def severity_from_level(level: int) -> Severity:
    """Map a syslog level (0-7) to a :class:`Severity`."""
    if level <= 3:
        return Severity.ERROR
    if level == 4:
        return Severity.WARNING
    return Severity.INFO


def _extract_priority(text: str) -> Tuple[Optional[Severity], str]:
    """Remove a ``<N>`` or ``kern  :err   :`` prefix and return its severity.

    Returns ``(None, text)`` unchanged when there is no such prefix.
    """
    match = _RAW_PRIORITY_RE.match(text)
    if match:
        severity = severity_from_level(int(match.group("pri")) & 7)
        return severity, text[match.end():].lstrip()
    match = _DECODED_PRIORITY_RE.match(text)
    if match:
        severity = severity_from_level(_LEVEL_NUMBERS[match.group("level")])
        return severity, text[match.end():]
    return None, text


def _json_text(value: Any) -> str:
    """Turn a journald JSON field into text.

    journald stores messages that are not valid UTF-8 as a list of byte values.
    """
    if value is None:
        return ""
    if isinstance(value, list):
        try:
            return bytes(value).decode("utf-8", errors="replace")
        except (TypeError, ValueError):
            return ""
    return str(value)


def _journal_json_timestamp(value: Any) -> Optional[str]:
    """Convert journald's microseconds-since-epoch string to an ISO UTC string."""
    try:
        moment = datetime.fromtimestamp(int(value) / 1_000_000, tz=timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    return moment.strftime("%Y-%m-%dT%H:%M:%S%z")


def _parse_journal_json(raw: str, text: str) -> Optional[LogEntry]:
    """Parse one ``journalctl -o json`` line, or return None if it is not one."""
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict) or "MESSAGE" not in data:
        return None

    message = _json_text(data["MESSAGE"])
    severity: Optional[Severity] = None
    priority = str(data.get("PRIORITY", ""))
    if priority.isdigit() and int(priority) <= 7:
        severity = severity_from_level(int(priority))
    source = data.get("SYSLOG_IDENTIFIER") or data.get("_COMM")
    host = data.get("_HOSTNAME")

    return LogEntry(
        raw=raw,
        message=message,
        severity=severity if severity is not None else detect_severity(message),
        timestamp=_journal_json_timestamp(data.get("__REALTIME_TIMESTAMP")),
        source=str(source) if source else None,
        host=str(host) if host else None,
    )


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

    if text.startswith("{"):
        json_entry = _parse_journal_json(raw, text)
        if json_entry is not None:
            return json_entry

    level_severity, text = _extract_priority(text)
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
            severity=_choose_severity(level_severity, message),
            timestamp=fields["timestamp"],
            source=source,
            host=fields.get("host"),
        )

    return LogEntry(
        raw=raw, message=text, severity=_choose_severity(level_severity, text)
    )


def _choose_severity(level_severity: Optional[Severity], message: str) -> Severity:
    """Prefer the real priority; fall back to keywords when there is none."""
    if level_severity is not None:
        return level_severity
    return detect_severity(message)


def parse_lines(lines: Iterable[str]) -> Iterator[LogEntry]:
    """Parse many lines lazily, skipping blank ones."""
    for line in lines:
        entry = parse_line(line)
        if entry is not None:
            yield entry
