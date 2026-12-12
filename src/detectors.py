"""Detect known Bluetooth failure patterns in parsed log entries.

A :class:`Rule` describes one failure (a name, a regular expression, a category,
a severity and some troubleshooting advice). :func:`detect_failures` runs every
rule over a list of :class:`~src.parser.LogEntry` objects and returns one
:class:`Finding` per rule that matched, together with the matching entries.

Two ways to teach the analyzer a new failure:

* add a ``Rule`` to :data:`DEFAULT_RULES` (and a test), or
* write a JSON rules file and load it with :func:`load_rules_file`
  (``python -m src.analyzer --rules my_rules.json``). Start from the built-in
  rules with ``python -m src.analyzer --dump-rules``.

Rules files are operator configuration, not end-user input: a pattern is a
regular expression, and a badly written one can be slow. Never load a rules
file supplied by an untrusted party.
"""

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union

from src.parser import LogEntry, Severity

# Built-in categories. Custom rules may use any other lowercase slug.
DEFAULT_CATEGORY = "general"


@dataclass(frozen=True)
class Rule:
    """One known failure pattern.

    Attributes:
        name: Short machine-friendly identifier, e.g. ``hci_command_timeout``.
        title: Human-readable title used in reports.
        pattern: Compiled regular expression searched in each entry message.
        advice: A first troubleshooting step for this failure.
        category: Group the failure belongs to (``hci``, ``firmware``,
            ``connection``, ``pairing``, ``adapter``, ``controller``, ...).
        severity: How serious the failure is, independent of the severity
            of the individual log lines that matched.
    """

    name: str
    title: str
    pattern: "re.Pattern[str]"
    advice: str
    category: str = DEFAULT_CATEGORY
    severity: Severity = Severity.ERROR


@dataclass(frozen=True)
class Finding:
    """A rule together with every log entry that matched it."""

    rule: Rule
    entries: Tuple[LogEntry, ...]

    @property
    def count(self) -> int:
        """How many log entries matched the rule."""
        return len(self.entries)

    @property
    def first(self) -> LogEntry:
        """The first matching entry (findings always have at least one)."""
        return self.entries[0]

    @property
    def last(self) -> LogEntry:
        """The last matching entry (the same as ``first`` for one match)."""
        return self.entries[-1]


def _rule(
    name: str,
    title: str,
    regex: str,
    advice: str,
    category: str = DEFAULT_CATEGORY,
    severity: Severity = Severity.ERROR,
) -> Rule:
    """Build a Rule, compiling the regex case-insensitively."""
    return Rule(name, title, re.compile(regex, re.IGNORECASE), advice, category, severity)


# Patterns avoid unbounded ".*" between keywords: on a long line with many
# repeated keywords it makes matching quadratic, which an uploaded file could
# abuse. ".{0,N}" keeps the cost linear. Keep new built-in rules the same way.
DEFAULT_RULES: Tuple[Rule, ...] = (
    _rule(
        "hci_command_timeout",
        "HCI command timeout",
        r"command 0x[0-9a-f]+ tx timeout",
        "The controller stopped answering HCI commands. Check the adapter "
        "firmware and USB power management (try a different port, "
        "'usbcore.autosuspend=-1'), then reload the driver.",
        category="hci",
        severity=Severity.ERROR,
    ),
    _rule(
        "hci_opcode_failed",
        "HCI opcode failed",
        r"opcode 0x[0-9a-f]+ failed",
        "A specific HCI command was rejected or timed out (-110 means "
        "timeout). Note the opcode and compare it with the Bluetooth "
        "specification and the vendor firmware notes.",
        category="hci",
        severity=Severity.ERROR,
    ),
    _rule(
        "firmware_load_failure",
        "Firmware load failure",
        r"firmware.{0,200}(?:failed|not found|error)|(?:failed|error).{0,200}firmware",
        "The kernel could not load adapter firmware. Install or update "
        "'linux-firmware' and check the file named in the message exists "
        "under /lib/firmware.",
        category="firmware",
        severity=Severity.ERROR,
    ),
    _rule(
        "connection_refused",
        "Connection refused or failed",
        r"connection refused|connect error|connection failed|failed to connect",
        "The remote device rejected or dropped the connection. Check it is "
        "powered, in range, not connected elsewhere, and still paired.",
        category="connection",
        severity=Severity.ERROR,
    ),
    _rule(
        "pairing_problem",
        "Pairing problem",
        r"retrying pairing|pairing (?:failed|timed out)|authentication failed",
        "Pairing did not complete. Remove the device from both sides "
        "('bluetoothctl remove <MAC>') and pair again.",
        category="pairing",
        severity=Severity.WARNING,
    ),
    _rule(
        "set_mode_failed",
        "Adapter mode change failed",
        r"failed to set mode",
        "The daemon could not power or reconfigure the adapter. Check "
        "'rfkill list', the adapter state in 'bluetoothctl show' and "
        "'systemctl status bluetooth'.",
        category="adapter",
        severity=Severity.ERROR,
    ),
    _rule(
        "rfkill_blocked",
        "Adapter blocked by rfkill",
        r"rfkill.{0,100}block|(?:soft|hard) blocked",
        "The radio is switched off. Run 'rfkill list' and "
        "'rfkill unblock bluetooth'; a hard block means a physical switch "
        "or BIOS setting.",
        category="adapter",
        severity=Severity.ERROR,
    ),
    _rule(
        "no_adapter",
        "No Bluetooth adapter available",
        r"no default controller|controller not available|no bluetooth adapter",
        "No usable adapter was found. Check 'lsusb' or 'lspci', make sure "
        "the driver module loaded, and that the bluetooth service is running.",
        category="adapter",
        severity=Severity.ERROR,
    ),
    _rule(
        "controller_reset",
        "Controller reset or hardware error",
        r"controller reset|reset failed|hardware error",
        "The controller was reset or reported a hardware error. This is "
        "often recovery from an earlier failure: look at the entries "
        "just before it.",
        category="controller",
        severity=Severity.WARNING,
    ),
)


def detect_failures(
    entries: Iterable[LogEntry],
    rules: Optional[Sequence[Rule]] = None,
) -> List[Finding]:
    """Run failure rules over entries.

    Args:
        entries: Parsed log entries.
        rules: Rules to apply; defaults to :data:`DEFAULT_RULES`.

    Returns:
        One :class:`Finding` for each rule that matched at least once, in the
        order the rules are defined. An entry may match more than one rule.
    """
    active_rules = DEFAULT_RULES if rules is None else rules
    entry_list = list(entries)  # entries may be a generator; we loop per rule

    findings: List[Finding] = []
    for rule in active_rules:
        matched = tuple(e for e in entry_list if rule.pattern.search(e.message))
        if matched:
            findings.append(Finding(rule=rule, entries=matched))
    return findings


# --- Rules configuration ----------------------------------------------------

class RuleConfigError(Exception):
    """Raised when a rules file or rule definition is invalid."""


MAX_RULES = 200
MAX_PATTERN_LENGTH = 500

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}\Z")
_CATEGORY_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}\Z")
_ALLOWED_KEYS = {"name", "title", "pattern", "advice", "category", "severity"}
_REQUIRED_KEYS = ("name", "title", "pattern")


def _text_field(item: Dict[str, Any], key: str, label: str, default: Optional[str] = None) -> str:
    """Read a string field from a rule definition, with a clear error."""
    if key not in item:
        if default is None:
            raise RuleConfigError(f"{label}: missing required field '{key}'")
        return default
    value = item[key]
    if not isinstance(value, str):
        raise RuleConfigError(f"{label}: field '{key}' must be a string")
    if default is None and not value.strip():
        raise RuleConfigError(f"{label}: field '{key}' must not be empty")
    return value


def rules_from_dicts(items: Any) -> List[Rule]:
    """Build and validate rules from plain dictionaries (e.g. parsed JSON).

    Each item needs ``name``, ``title`` and ``pattern``; ``advice``,
    ``category`` and ``severity`` are optional. Patterns are always matched
    case-insensitively. Unknown keys are rejected so typos are not silently
    ignored.

    Raises:
        RuleConfigError: If anything is invalid. The message names the rule.
    """
    if not isinstance(items, list):
        raise RuleConfigError("rules must be a list of rule objects")
    if not items:
        raise RuleConfigError("rules list is empty; at least one rule is required")
    if len(items) > MAX_RULES:
        raise RuleConfigError(f"too many rules ({len(items)}); the limit is {MAX_RULES}")

    rules: List[Rule] = []
    seen = set()
    for index, item in enumerate(items, start=1):
        label = f"rule #{index}"
        if not isinstance(item, dict):
            raise RuleConfigError(f"{label}: must be an object")
        unknown = sorted(set(item) - _ALLOWED_KEYS)
        if unknown:
            raise RuleConfigError(f"{label}: unknown field(s) {', '.join(unknown)}")

        name = _text_field(item, "name", label)
        label = f"rule '{name}'"
        if not _NAME_RE.match(name):
            raise RuleConfigError(
                f"{label}: name must be lowercase letters, digits and '_' "
                "and start with a letter (max 64 characters)"
            )
        if name in seen:
            raise RuleConfigError(f"{label}: duplicate rule name")
        seen.add(name)

        title = _text_field(item, "title", label)
        regex = _text_field(item, "pattern", label)
        advice = _text_field(item, "advice", label, default="")
        category = _text_field(item, "category", label, default=DEFAULT_CATEGORY)
        severity_text = _text_field(item, "severity", label, default="ERROR")

        if len(regex) > MAX_PATTERN_LENGTH:
            raise RuleConfigError(
                f"{label}: pattern is longer than {MAX_PATTERN_LENGTH} characters"
            )
        try:
            pattern = re.compile(regex, re.IGNORECASE)
        except re.error as exc:
            raise RuleConfigError(f"{label}: invalid regular expression ({exc})") from exc
        if not _CATEGORY_RE.match(category):
            raise RuleConfigError(
                f"{label}: category must be a lowercase slug such as 'hci' or 'my-area'"
            )
        try:
            severity = Severity[severity_text.upper()]
        except KeyError:
            raise RuleConfigError(
                f"{label}: severity must be ERROR, WARNING or INFO, got {severity_text!r}"
            ) from None

        rules.append(Rule(name, title, pattern, advice, category, severity))
    return rules


def rules_to_dicts(rules: Sequence[Rule]) -> List[Dict[str, str]]:
    """Convert rules to plain dictionaries (the inverse of :func:`rules_from_dicts`)."""
    return [
        {
            "name": rule.name,
            "title": rule.title,
            "pattern": rule.pattern.pattern,
            "advice": rule.advice,
            "category": rule.category,
            "severity": rule.severity.value,
        }
        for rule in rules
    ]


def load_rules_file(path: Union[str, Path]) -> List[Rule]:
    """Load rules from a JSON file.

    The file is either a list of rule objects or ``{"rules": [...]}``.

    Raises:
        RuleConfigError: If the file cannot be read, is not valid JSON, or
            contains an invalid rule.
    """
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise RuleConfigError(f"Rules file not found: {path}") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise RuleConfigError(f"Cannot read rules file {path}: {exc}") from exc
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise RuleConfigError(f"Rules file {path} is not valid JSON: {exc}") from exc
    if isinstance(data, dict):
        if set(data) != {"rules"}:
            raise RuleConfigError(
                f"Rules file {path}: an object must contain only the key 'rules'"
            )
        data = data["rules"]
    return rules_from_dicts(data)
