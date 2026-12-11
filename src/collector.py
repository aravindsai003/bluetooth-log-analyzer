"""Collect Bluetooth logs live from the system (journalctl and dmesg).

Both functions return a list of raw text lines that can be passed straight to
:func:`src.parser.parse_lines`.

Safety notes:
    * Commands are run **without a shell** (``subprocess.run`` with a list), so
      user-supplied values can never be interpreted as shell syntax.
    * User-supplied values are validated and may not start with ``-``, so they
      cannot be mistaken for extra command-line options.
    * Every call has a timeout.
"""

import re
import subprocess
from typing import List, Optional, Sequence

DEFAULT_UNIT = "bluetooth"
DEFAULT_TIMEOUT_SECONDS = 30

# systemd unit names: letters, digits and  @ . _ : -   (never starting with "-")
_UNIT_RE = re.compile(r"^[A-Za-z0-9@._:][A-Za-z0-9@._:-]*\Z")
# --since values such as "today", "1 hour ago", "2026-12-10 06:00:00"
_SINCE_RE = re.compile(r"^[A-Za-z0-9:][A-Za-z0-9 :.+_-]*\Z")
# Kernel messages that belong to Bluetooth (subsystem, HCI devices, drivers).
_DMESG_BLUETOOTH_RE = re.compile(
    r"bluetooth|\bhci\d+\b|\bbt(?:usb|intel|rtl|bcm|mtk|qca)\b", re.IGNORECASE
)


class CollectorError(Exception):
    """Raised when logs cannot be collected from the system."""


def _run(command: Sequence[str], timeout: int = DEFAULT_TIMEOUT_SECONDS) -> str:
    """Run a command and return its standard output.

    Raises:
        CollectorError: If the program is missing, times out, cannot be run, or
            exits with an error.
    """
    program = command[0]
    try:
        completed = subprocess.run(
            list(command),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise CollectorError(f"Command not found: {program}") from exc
    except subprocess.TimeoutExpired as exc:
        raise CollectorError(f"{program} did not finish within {timeout} seconds") from exc
    except OSError as exc:
        raise CollectorError(f"Cannot run {program}: {exc}") from exc

    stderr = (completed.stderr or "").strip()
    permission_problem = bool(
        re.search(r"not permitted|permission denied|insufficient permissions", stderr, re.I)
    )
    if completed.returncode != 0 or (permission_problem and not completed.stdout.strip()):
        detail = stderr or f"exit status {completed.returncode}"
        hint = " (try running with sudo)" if permission_problem else ""
        raise CollectorError(f"{program} failed: {detail}{hint}")
    return completed.stdout


def collect_journal(
    unit: str = DEFAULT_UNIT,
    since: Optional[str] = None,
) -> List[str]:
    """Collect a systemd unit's log with ``journalctl``.

    Args:
        unit: Unit name, e.g. ``bluetooth`` (the BlueZ daemon).
        since: Optional start time understood by journalctl, such as
            ``"today"`` or ``"1 hour ago"``.

    Raises:
        CollectorError: For an invalid argument or if journalctl fails.
    """
    if not _UNIT_RE.match(unit):
        raise CollectorError(f"Invalid unit name: {unit!r}")
    # "-o json" keeps journald's real PRIORITY field, which the parser uses
    # for severity instead of guessing from the message text.
    command = ["journalctl", "-u", unit, "--no-pager", "-o", "json"]
    if since is not None:
        if not _SINCE_RE.match(since):
            raise CollectorError(f"Invalid --since value: {since!r}")
        command += ["--since", since]
    return [line for line in _run(command).splitlines() if not _is_journal_marker(line)]


def _is_journal_marker(line: str) -> bool:
    """True for journalctl's own notes such as ``-- No entries --``.

    They are not log messages, so they must not be counted as entries.
    """
    stripped = line.strip()
    return stripped.startswith("-- ") and stripped.endswith(" --")


def collect_dmesg() -> List[str]:
    """Collect Bluetooth-related kernel messages with ``dmesg``.

    Only lines that mention Bluetooth, an ``hciN`` device or a Bluetooth driver
    are kept.

    Raises:
        CollectorError: If dmesg fails (reading the kernel log needs root
            when the ``kernel.dmesg_restrict`` setting is 1).
    """
    # "--decode" prefixes each line with "facility:level:", the real kernel
    # log level, which the parser uses for severity.
    lines = _run(["dmesg", "--decode"]).splitlines()
    return [line for line in lines if _DMESG_BLUETOOTH_RE.search(line)]
