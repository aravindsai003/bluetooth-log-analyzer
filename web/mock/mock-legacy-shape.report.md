> MOCK REPORT: generated offline from a sample log for frontend development.

# Bluetooth Log Analysis Report

- **Source:** `journal_sample.log`
- **Generated:** 2026-12-11 05:36:32
- **Entries analysed:** 11
- **Time span:** `Dec 09 06:40:01` to `Dec 09 06:44:02`

## Summary

| Severity | Count |
|---|---|
| ERROR | 2 |
| WARNING | 2 |
| INFO | 7 |

Entries by source: bluetoothd (8), systemd (2), (unknown) (1)

## Detected failures

### 1. Connection refused or failed (1 occurrence)

- **Rule:** `connection_refused`
- **Category:** `connection`
- **Severity:** ERROR
- **First seen:** `[Dec 09 06:43:05] bluetoothd: connect error: Connection refused (111)`
- **Suggested first step:** The remote device rejected or dropped the connection. Check it is powered, in range, not connected elsewhere, and still paired.

### 2. Pairing problem (1 occurrence)

- **Rule:** `pairing_problem`
- **Category:** `pairing`
- **Severity:** WARNING
- **First seen:** `[Dec 09 06:44:02] bluetoothd: Retrying pairing with <MAC>`
- **Suggested first step:** Pairing did not complete. Remove the device from both sides ('bluetoothctl remove <MAC>') and pair again.

### 3. Adapter mode change failed (1 occurrence)

- **Rule:** `set_mode_failed`
- **Category:** `adapter`
- **Severity:** ERROR
- **First seen:** `[Dec 09 06:42:10] bluetoothd: Failed to set mode: Failed (0x03)`
- **Suggested first step:** The daemon could not power or reconfigure the adapter. Check 'rfkill list', the adapter state in 'bluetoothctl show' and 'systemctl status bluetooth'.

## Most repeated problems

- 1 x WARNING: `Battery Provider Manager is deprecated`
- 1 x ERROR: `Failed to set mode: Failed (<HEX>)`
- 1 x WARNING: `Retrying pairing with <MAC>`
- 1 x ERROR: `connect error: Connection refused (<N>)`

## First 2 error entries

- `[Dec 09 06:42:10] bluetoothd: Failed to set mode: Failed (0x03)`
- `[Dec 09 06:43:05] bluetoothd: connect error: Connection refused (111)`
