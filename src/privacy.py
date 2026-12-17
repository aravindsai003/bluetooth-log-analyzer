"""Helpers for keeping private data out of reports.

Bluetooth logs contain device MAC addresses, which identify a person's
devices. Reports are meant to be shared, so they mask MAC addresses by default.
"""

import re

# Six hex pairs separated by ":", "-" or "_", e.g. AA:BB:CC:DD:EE:FF. The "_" form
# is how BlueZ writes an address inside a D-Bus object path
# (/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF), which bluetoothd logs all the time.
# Addresses written without separators or with dots are NOT recognised: a bare run of
# 12 hex digits is also the last group of every Bluetooth UUID, so masking it would
# damage useful diagnostics.
#
# No letter or digit may touch the address. That keeps whole octets (the "AC" in
# the word "MAC" must not start a match) and leaves date-like strings such as
# 2026-12-12-18-54-30 alone. It deliberately does NOT use "\\b": "_" counts as a
# word character, so "dev_AA:BB:CC:DD:EE:FF" or "capture_AA:BB:CC:DD:EE:FF.log"
# would have kept the address in clear text. Masking too much is cosmetic;
# missing an address is a privacy leak.
_MAC_RE = re.compile(r"(?<![0-9A-Za-z])(?:[0-9A-Fa-f]{2}[:_-]){5}[0-9A-Fa-f]{2}(?![0-9A-Za-z])")

MAC_PLACEHOLDER = "<MAC>"


def redact_macs(text: str, placeholder: str = MAC_PLACEHOLDER) -> str:
    """Replace every MAC address in ``text`` with ``placeholder``."""
    return _MAC_RE.sub(placeholder, text)
