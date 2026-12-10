"""Detect known Bluetooth failure patterns in parsed log entries.

A :class:`Rule` describes one failure (a name, a regular expression and some
troubleshooting advice). :func:`detect_failures` runs every rule over a list of
:class:`~src.parser.LogEntry` objects and returns one :class:`Finding` per rule
that matched, together with the matching entries.

To teach the analyzer a new failure, add a ``Rule`` to :data:`DEFAULT_RULES`
and a test for it. Nothing else needs to change.
"""

import re
from dataclasses import dataclass
from typing import Iterable, List, Optional, Sequence, Tuple

from src.parser import LogEntry


@dataclass(frozen=True)
class Rule:
    """One known failure pattern.

    Attributes:
        name: Short machine-friendly identifier, e.g. ``hci_command_timeout``.
        title: Human-readable title used in reports.
        pattern: Compiled regular expression searched in each entry message.
        advice: A first troubleshooting step for this failure.
    """

    name: str
    title: str
    pattern: "re.Pattern[str]"
    advice: str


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


def _rule(name: str, title: str, regex: str, advice: str) -> Rule:
    """Build a Rule, compiling the regex case-insensitively."""
    return Rule(name, title, re.compile(regex, re.IGNORECASE), advice)


DEFAULT_RULES: Tuple[Rule, ...] = (
    _rule(
        "hci_command_timeout",
        "HCI command timeout",
        r"command 0x[0-9a-f]+ tx timeout",
        "The controller stopped answering HCI commands. Check the adapter "
        "firmware and USB power management (try a different port, "
        "'usbcore.autosuspend=-1'), then reload the driver.",
    ),
    _rule(
        "hci_opcode_failed",
        "HCI opcode failed",
        r"opcode 0x[0-9a-f]+ failed",
        "A specific HCI command was rejected or timed out (-110 means "
        "timeout). Note the opcode and compare it with the Bluetooth "
        "specification and the vendor firmware notes.",
    ),
    _rule(
        "firmware_load_failure",
        "Firmware load failure",
        r"firmware.*(?:failed|not found|error)|(?:failed|error).*firmware",
        "The kernel could not load adapter firmware. Install or update "
        "'linux-firmware' and check the file named in the message exists "
        "under /lib/firmware.",
    ),
    _rule(
        "connection_refused",
        "Connection refused or failed",
        r"connection refused|connect error|connection failed|failed to connect",
        "The remote device rejected or dropped the connection. Check it is "
        "powered, in range, not connected elsewhere, and still paired.",
    ),
    _rule(
        "pairing_problem",
        "Pairing problem",
        r"retrying pairing|pairing (?:failed|timed out)|authentication failed",
        "Pairing did not complete. Remove the device from both sides "
        "('bluetoothctl remove <MAC>') and pair again.",
    ),
    _rule(
        "set_mode_failed",
        "Adapter mode change failed",
        r"failed to set mode",
        "The daemon could not power or reconfigure the adapter. Check "
        "'rfkill list', the adapter state in 'bluetoothctl show' and "
        "'systemctl status bluetooth'.",
    ),
    _rule(
        "rfkill_blocked",
        "Adapter blocked by rfkill",
        r"rfkill.*block|(?:soft|hard) blocked",
        "The radio is switched off. Run 'rfkill list' and "
        "'rfkill unblock bluetooth'; a hard block means a physical switch "
        "or BIOS setting.",
    ),
    _rule(
        "no_adapter",
        "No Bluetooth adapter available",
        r"no default controller|controller not available|no bluetooth adapter",
        "No usable adapter was found. Check 'lsusb' or 'lspci', make sure "
        "the driver module loaded, and that the bluetooth service is running.",
    ),
    _rule(
        "controller_reset",
        "Controller reset or hardware error",
        r"controller reset|reset failed|hardware error",
        "The controller was reset or reported a hardware error. This is "
        "often recovery from an earlier failure: look at the entries "
        "just before it.",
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
