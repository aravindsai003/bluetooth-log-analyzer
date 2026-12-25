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
        r"command (?:0x[0-9a-f]+ )?tx timeout",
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
        r"firmware.{0,200}(?:failed|not found|error|timeout|timed out)"
        r"|(?:failed|error).{0,200}firmware|device boot timeout"
        r"|\bfw\b.{0,100}(?:fail|timeout|timed out|error)|download poll status timeout"
        r"|patch is corrupted|invalid size of firmware file"
        r"|failed to request (?:rampatch|nvm) file|rampatch file version did not match"
        r"|failed to request file"
        r"|firmware (?:too small|declares no sections|section count too large|truncated"
        r"|section \d+ out of bounds)|cbmcu firmware has no phase",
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
        r"retrying pairing|pairing (?:failed|timed out)"
        r"|authentication ?(?:failed|timeout|rejected)|failed requesting authentication"
        r"|failed to fall back to legacy smp|refusing legacy fallback"
        r"|remote and local public keys are identical|unexpected smp pairing confirm",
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
        r"controller reset|hardware error",
        "The controller was reset or reported a hardware error. This is "
        "often recovery from an earlier failure: look at the entries "
        "just before it.",
        category="controller",
        severity=Severity.WARNING,
    ),
    _rule(
        "controller_not_accepting_commands",
        "Controller stopped accepting commands",
        r"controller not accepting commands",
        "The controller reports it can take no more HCI commands and the "
        "kernel gave up waiting. It usually tries to recover by resetting "
        "the adapter. If it keeps happening, reload the driver "
        "('modprobe -r btusb && modprobe btusb'), update the firmware and "
        "check USB power management.",
        category="controller",
        severity=Severity.ERROR,
    ),
    _rule(
        "hci_frame_reassembly_failed",
        "HCI frame reassembly failed",
        r"frame reassembly failed",
        "A corrupted HCI frame arrived from the controller (for example "
        "-84, illegal byte sequence). Suspect the transport: the cable, "
        "UART speed or device-tree settings on serial adapters, or a "
        "failing adapter.",
        category="hci",
        severity=Severity.ERROR,
    ),
    _rule(
        "hci_link_tx_timeout",
        "Link transmit timeout (stalled connection)",
        r"link tx timeout|killing stalled connection",
        "A connection stopped transmitting and the kernel dropped it. The "
        "remote device may be out of range, hung or in a noisy radio "
        "environment. Compare with the nearby entries to see which device.",
        category="hci",
        severity=Severity.ERROR,
    ),
    _rule(
        "hci_unexpected_event",
        "Unexpected HCI event",
        r"unexpected event for opcode",
        "The controller sent an event that did not match the command in "
        "progress, which points to a firmware or driver bug. Note the "
        "opcode and check for a newer firmware or kernel.",
        category="hci",
        severity=Severity.WARNING,
    ),
    _rule(
        "usb_transport_error",
        "USB transport error",
        r"urb .{0,40}failed to resubmit|urb \S+ submission failed"
        r"|failed usb_autopm_get_interface|set usb alt:\(\d+\) failed"
        r"|failed to set interface \d+, alt \d+",
        "The adapter's USB transport failed, often because the adapter was "
        "unplugged, reset or lost power (a negative number such as -19 is "
        "the error code). Check 'dmesg' for USB disconnects, the port, "
        "hub power and USB autosuspend.",
        category="adapter",
        severity=Severity.ERROR,
    ),
    _rule(
        "acl_unknown_handle",
        "Data for an unknown connection",
        r"(?:acl|sco|iso) packet for unknown connection handle",
        "Data arrived for a connection the kernel no longer knows, usually "
        "right after a disconnect. One or two are harmless; many suggest "
        "an unstable link or controller.",
        category="connection",
        severity=Severity.WARNING,
    ),
    _rule(
        "profile_connect_failed",
        "Profile connection failed",
        r"profile connect failed for",
        "BlueZ could not connect a profile (for example audio). The text "
        "after the colon is the reason. 'Protocol not available' often "
        "means the service for that profile is missing, such as no "
        "PipeWire or PulseAudio Bluetooth support running.",
        category="connection",
        severity=Severity.ERROR,
    ),
    _rule(
        "l2cap_data_error",
        "L2CAP data dropped or rejected",
        r"dropping l2cap data|no credits to receive le l2cap"
        r"|too (?:big|much) le l2cap",
        "The kernel dropped or rejected L2CAP data (buffer overflow, no "
        "credits or oversized packets). Usually a misbehaving remote "
        "device or application; note which device and profile were active.",
        category="connection",
        severity=Severity.WARNING,
    ),
    _rule(
        "controller_reset_failed",
        "Controller reset failed",
        r"reset.{0,60}\bfail|fail(?:ed|ure)?\b.{0,40}reset|reset timeout",
        "Resetting the controller did not work, so the adapter may be stuck "
        "(a plain 'reset' event is reported separately as a warning). "
        "Power-cycle the adapter (unplug a USB adapter, or shut down fully "
        "instead of rebooting), update the firmware, and look at the "
        "entries before it for the original failure.",
        category="controller",
        severity=Severity.ERROR,
    ),
    _rule(
        "vendor_command_failed",
        "Vendor control command failed or timed out",
        r"wmt command (?:timed out|interrupted)|failed to send wmt|failed wmt"
        r"|(?:patch status|section) query timeout|d0 move timeout"
        r"|lpm transaction timeout|timeout \(\d+ ms\)\s+on alive interrupt",
        "A vendor-specific command to the controller (for example the "
        "MediaTek 'wmt' commands used while loading its firmware patch) "
        "did not complete. Check that the firmware files exist and are "
        "current, power-cycle the adapter, and review USB, SDIO or PCIe "
        "power management for the device.",
        category="controller",
        severity=Severity.ERROR,
    ),
    _rule(
        "page_timeout",
        "Remote device did not answer (page timeout)",
        r"page timeout|connectionattemptfailed",
        "The adapter tried to connect and the other device never replied "
        "(BlueZ reports this as 'Page Timeout'). The device is usually off, "
        "out of range, asleep, or already connected to another host. Power "
        "it on, bring it closer, disconnect it from other hosts and retry.",
        category="connection",
        severity=Severity.ERROR,
    ),
    _rule(
        "vendor_setup_failed",
        "Adapter setup command failed (vendor driver)",
        # Not for firmware-file or reset lines: firmware_load_failure and
        # controller_reset_failed report those, so one line is never counted twice.
        r"^(?!.{0,300}(?:firmware|reset|request file)).{0,300}?(?:\bintel\b.{0,80}\bfailed\b"
        r"|failed to (?:send|load) intel\b"
        r"|(?:entering|exiting) manufacturer mode failed"
        r"|\bbcm\d*:.{0,60}\bfailed\b|\bbcm\d+ command failed"
        r"|\bcsr: .{0,40}failed\b|\bmarvell\b.{0,40}\bfailed\b"
        r"|change address command failed)",
        "A setup command that the driver sends to a Broadcom, CSR, Intel, "
        "Marvell or Qualcomm adapter while bringing it up failed. The number in "
        "brackets is the error code (-5 is an I/O error, -110 a timeout). "
        "The adapter may only be partly initialised: check for a newer "
        "kernel and 'linux-firmware', power-cycle it, and look at the "
        "lines just before for the first failure.",
        category="controller",
        severity=Severity.ERROR,
    ),
    _rule(
        "hci_malformed_data",
        "Malformed or corrupted HCI data",
        r"malformed (?:hci |le )?(?:event|command complete)"
        r"|unexpected (?:cc|event|subevent) 0x[0-9a-f]+ (?:length|with no status)"
        r"|received unexpected hci event|last event is not cmd complete"
        r"|invalid response length for|corrupted (?:acl|sco) packet"
        r"|(?:acl|sco|iso) packet too small",
        "The controller (or the transport to it) delivered an HCI event or "
        "data packet the kernel could not parse. That points to a firmware "
        "or driver bug, a flaky USB or UART link, or power problems. Update "
        "the kernel and firmware, try another port or cable, and note the "
        "event number in the message.",
        category="hci",
        severity=Severity.WARNING,
    ),
    _rule(
        "scan_or_advertising_failed",
        "Scanning or advertising failed",
        r"failed to (?:disable|reenable) (?:le scan|adv)"
        r"|unable to (?:disable scanning|add to allow list|remove from allow list"
        r"|add to resolve list|set privacy mode|disable address resolution"
        r"|disable ll privacy|enable ll privacy)"
        r"|(?:disable|stop background|start background) scanning failed"
        r"|pause advertising failed|inquiry failed: status|failed to cancel inquiry",
        "The kernel could not change the adapter's scanning or advertising "
        "state, so discovery or background reconnection may not work. Often "
        "a controller that is busy, resetting or lacking a feature; restart "
        "Bluetooth ('systemctl restart bluetooth') and look for a controller "
        "reset or HCI timeout just before.",
        category="adapter",
        severity=Severity.WARNING,
    ),
    _rule(
        "soc_setup_failed",
        "Qualcomm or MediaTek adapter setup failed",
        # Qualcomm (QCA) and MediaTek driver wording. Firmware-file lines are left
        # to firmware_load_failure so one line is never counted twice.
        r"^(?!.{0,300}(?:firmware|request file|change address)).{0,300}?(?:\bqca\b.{0,60}\b(?:failed|mismatch|wrong packet|error stat)"
        r"|changing mediatek device address failed"
        r"|failed to (?:power on data ram|(?:write|read) uhw reg|get (?:device id|fw \w+)"
        r"|apply iso setting|register coredump|\w+ cbmcu)"
        r"|cbmcu section query status error|unexpected cbmcu patch status"
        r"|unsupported hardware variant)",
        "A setup command that the driver sends to a Qualcomm (QCA) or MediaTek "
        "adapter while bringing it up failed. The number in brackets is the "
        "error code (-5 is an I/O error, -110 a timeout). The adapter may only "
        "be partly initialised: check for a newer kernel and 'linux-firmware', "
        "power-cycle it, and look at the lines just before for the first failure.",
        category="controller",
        severity=Severity.ERROR,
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
