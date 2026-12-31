# Bluetooth regression comparison

Generated: 2026-12-11T05:30:00Z | format 1.0

## Verdict: FAIL (mixed)

- New error-level problem: Connection refused or failed (1x)
- Error-level problem got worse: HCI command timeout (from 2x to 5x)

| | Baseline | Candidate |
|---|---|---|
| Build | `Build 41` | `Build 42` |
| Log file | `compare_baseline.log` | `compare_candidate.log` |
| Kernel | `6.11.4-300.fc41.x86_64` | `6.12.1-200.fc41.x86_64` |
| Entries | 15 | 19 |
| Error lines | 5 | 9 |
| Warning lines | 0 | 1 |
| Info lines | 9 | 8 |
| Known problems | 5 | 5 |

## Summary

| New | Fixed | Still present | Worse | Better | Same |
|---|---|---|---|---|---|
| 2 | 2 | 3 | 1 | 1 | 1 |

## Problems

Regressions first. Counts are matching log lines; the rate per 1,000 entries allows for logs of different length.

| Change | Problem | Severity | Area | Baseline | Candidate |
|---|---|---|---|---|---|
| NEW | Connection refused or failed | ERROR | connection | - | 1x (55.56 per 1,000) |
| NEW | Pairing problem | WARNING | pairing | - | 2x (111.11 per 1,000) |
| worse (+3) | HCI command timeout | ERROR | hci | 2x (142.86 per 1,000) | 5x (277.78 per 1,000) |
| same (0) | Controller reset or hardware error | WARNING | controller | 1x (71.43 per 1,000) | 1x (55.56 per 1,000) |
| better (-1) | HCI opcode failed | ERROR | hci | 2x (142.86 per 1,000) | 1x (55.56 per 1,000) |
| fixed | Firmware load failure | ERROR | firmware | 1x (71.43 per 1,000) | - |
| fixed | Data for an unknown connection | WARNING | connection | 2x (142.86 per 1,000) | - |

### Example lines for new or worse problems

- **Connection refused or failed**: first seen `[19.554901] bluetoothd[812]: Connection refused (111) for <MAC>`
  - First step: The remote device rejected or dropped the connection. Check it is powered, in range, not connected elsewhere, and still paired.
- **Pairing problem**: first seen `[16.770456] bluetoothd[812]: Pairing failed with device <MAC>`
  - First step: Pairing did not complete. Remove the device from both sides ('bluetoothctl remove &lt;MAC&gt;') and pair again.
- **HCI command timeout**: first seen `[7.310987] Bluetooth: hci0: command 0x0c03 tx timeout`
  - First step: The controller stopped answering HCI commands. Check the adapter firmware and USB power management (try a different port, 'usbcore.autosuspend=-1'), then reload the driver.

## Areas

| Area | Outcome | New | Fixed | Still present | Baseline | Candidate |
|---|---|---|---|---|---|---|
| pairing | regressed | 1 | 0 | 0 | 0x | 2x |
| connection | mixed | 1 | 1 | 0 | 2x | 1x |
| hci | mixed | 0 | 0 | 2 | 4x | 6x |
| controller | unchanged | 0 | 0 | 1 | 1x | 1x |
| firmware | improved | 0 | 1 | 0 | 1x | 0x |

## Error lines no rule matched

Baseline: 0. Candidate: 1.

## Notes

- The candidate has more error lines that no known rule matches (0 before, 1 now). Read them in the candidate's log entries: they may be a new problem this tool does not detect yet.

## Limits

- Only problems that a detection rule knows are compared, by rule name.
- Counts are matching log lines. They depend on how long each log is and on what the test did, so compare logs from the same test where you can.
