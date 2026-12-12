# Bluetooth Log Analysis Report

- **Source:** `large_sample.log`
- **Generated:** 2026-12-12 05:51:46 UTC
- **Entries analysed:** 153
- **Time span:** `2026-12-09T06:00:00+0530` to `2026-12-09T06:17:23+0530`

## Summary

| Severity | Count |
|---|---|
| ERROR | 10 |
| WARNING | 6 |
| INFO | 137 |

Entries by source: bluetoothd (151), (unknown) (2)

## Detected failures

### 1. Connection refused or failed (6 occurrences)

- **Rule:** `connection_refused`
- **Category:** `connection`
- **Severity:** ERROR
- **First seen:** `[2026-12-09T06:00:35+0530] bluetoothd: connect error: Connection refused (111) to device <MAC>`
- **Suggested first step:** The remote device rejected or dropped the connection. Check it is powered, in range, not connected elsewhere, and still paired.

### 2. Pairing problem (6 occurrences)

- **Rule:** `pairing_problem`
- **Category:** `pairing`
- **Severity:** WARNING
- **First seen:** `[2026-12-09T06:01:17+0530] bluetoothd: Retrying pairing with <MAC>`
- **Suggested first step:** Pairing did not complete. Remove the device from both sides ('bluetoothctl remove <MAC>') and pair again.

### 3. Adapter mode change failed (4 occurrences)

- **Rule:** `set_mode_failed`
- **Category:** `adapter`
- **Severity:** ERROR
- **First seen:** `[2026-12-09T06:02:20+0530] bluetoothd: Failed to set mode: Failed (0x03)`
- **Suggested first step:** The daemon could not power or reconfigure the adapter. Check 'rfkill list', the adapter state in 'bluetoothctl show' and 'systemctl status bluetooth'.

## Most repeated problems

- 6 x WARNING: `Retrying pairing with <MAC>`
- 6 x ERROR: `connect error: Connection refused (<N>) to device <MAC>`
- 4 x ERROR: `Failed to set mode: Failed (<HEX>)`

## First 10 error entries

- `[2026-12-09T06:00:35+0530] bluetoothd: connect error: Connection refused (111) to device <MAC>`
- `[2026-12-09T06:02:20+0530] bluetoothd: Failed to set mode: Failed (0x03)`
- `[2026-12-09T06:03:30+0530] bluetoothd: connect error: Connection refused (111) to device <MAC>`
- `[2026-12-09T06:06:25+0530] bluetoothd: connect error: Connection refused (111) to device <MAC>`
- `[2026-12-09T06:07:00+0530] bluetoothd: Failed to set mode: Failed (0x03)`
- `[2026-12-09T06:09:20+0530] bluetoothd: connect error: Connection refused (111) to device <MAC>`
- `[2026-12-09T06:11:40+0530] bluetoothd: Failed to set mode: Failed (0x03)`
- `[2026-12-09T06:12:15+0530] bluetoothd: connect error: Connection refused (111) to device <MAC>`
- `[2026-12-09T06:15:10+0530] bluetoothd: connect error: Connection refused (111) to device <MAC>`
- `[2026-12-09T06:16:20+0530] bluetoothd: Failed to set mode: Failed (0x03)`
