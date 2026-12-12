> MOCK REPORT: generated offline from a sample log for frontend development.

# Bluetooth Log Analysis Report

- **Source:** `journal_json_sample.log`
- **Generated:** 2026-12-11 05:36:32
- **Entries analysed:** 7
- **Time span:** `2025-12-10T01:20:00+0000` to `2025-12-10T01:26:00+0000`

## Summary

| Severity | Count |
|---|---|
| ERROR | 2 |
| WARNING | 1 |
| INFO | 4 |

Entries by source: bluetoothd (7)

## Detected failures

### 1. Connection refused or failed (1 occurrence)

- **Rule:** `connection_refused`
- **Category:** `connection`
- **Severity:** ERROR
- **First seen:** `[2025-12-10T01:23:00+0000] bluetoothd: connect error: Connection refused (111)`
- **Suggested first step:** The remote device rejected or dropped the connection. Check it is powered, in range, not connected elsewhere, and still paired.

### 2. Pairing problem (1 occurrence)

- **Rule:** `pairing_problem`
- **Category:** `pairing`
- **Severity:** WARNING
- **First seen:** `[2025-12-10T01:25:00+0000] bluetoothd: Retrying pairing with <MAC>`
- **Suggested first step:** Pairing did not complete. Remove the device from both sides ('bluetoothctl remove <MAC>') and pair again.

### 3. Adapter mode change failed (1 occurrence)

- **Rule:** `set_mode_failed`
- **Category:** `adapter`
- **Severity:** ERROR
- **First seen:** `[2025-12-10T01:22:00+0000] bluetoothd: Failed to set mode: Failed (0x03)`
- **Suggested first step:** The daemon could not power or reconfigure the adapter. Check 'rfkill list', the adapter state in 'bluetoothctl show' and 'systemctl status bluetooth'.

## Most repeated problems

- 1 x WARNING: `Battery Provider Manager is deprecated`
- 1 x ERROR: `Failed to set mode: Failed (<HEX>)`
- 1 x ERROR: `connect error: Connection refused (<N>)`

## First 2 error entries

- `[2025-12-10T01:22:00+0000] bluetoothd: Failed to set mode: Failed (0x03)`
- `[2025-12-10T01:23:00+0000] bluetoothd: connect error: Connection refused (111)`
