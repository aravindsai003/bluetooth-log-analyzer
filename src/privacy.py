"""Helpers for keeping private data out of reports.

Bluetooth logs contain device MAC addresses, which identify a person's
devices. Reports are meant to be shared, so they mask MAC addresses by default.
"""

import re

# Six hex pairs separated by ":" or "-", e.g. AA:BB:CC:DD:EE:FF
_MAC_RE = re.compile(r"\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b")

MAC_PLACEHOLDER = "<MAC>"


def redact_macs(text: str, placeholder: str = MAC_PLACEHOLDER) -> str:
    """Replace every MAC address in ``text`` with ``placeholder``."""
    return _MAC_RE.sub(placeholder, text)
