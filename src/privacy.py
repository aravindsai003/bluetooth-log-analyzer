"""Helpers for keeping private data out of reports.

Bluetooth logs contain device MAC addresses, which identify a person's
devices. Reports are meant to be shared, so they mask MAC addresses by default.
"""

import re

# Six hex pairs separated by ":" or "-", e.g. AA:BB:CC:DD:EE:FF.
#
# No letter or digit may touch the address. That keeps whole octets (the "AC" in
# the word "MAC" must not start a match) and leaves date-like strings such as
# 2026-12-12-18-54-30 alone. It deliberately does NOT use "\\b": "_" counts as a
# word character, so "dev_AA:BB:CC:DD:EE:FF" or "capture_AA:BB:CC:DD:EE:FF.log"
# would have kept the address in clear text. Masking too much is cosmetic;
# missing an address is a privacy leak.
_MAC_RE = re.compile(r"(?<![0-9A-Za-z])(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}(?![0-9A-Za-z])")

MAC_PLACEHOLDER = "<MAC>"


def redact_macs(text: str, placeholder: str = MAC_PLACEHOLDER) -> str:
    """Replace every MAC address in ``text`` with ``placeholder``."""
    return _MAC_RE.sub(placeholder, text)
