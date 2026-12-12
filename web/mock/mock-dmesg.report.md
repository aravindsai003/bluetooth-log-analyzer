> MOCK REPORT: generated offline from a sample log for frontend development.

# Bluetooth Log Analysis Report

- **Source:** `dmesg_sample.log`
- **Generated:** 2026-12-11 05:36:32
- **Entries analysed:** 12
- **Time span:** `3.512345` to `25.000001`

## Summary

| Severity | Count |
|---|---|
| ERROR | 3 |
| WARNING | 2 |
| INFO | 7 |

Entries by source: Bluetooth (11), NET (1)

## Detected failures

### 1. HCI command timeout (1 occurrence)

- **Rule:** `hci_command_timeout`
- **Category:** `hci`
- **Severity:** ERROR
- **First seen:** `[12.883301] Bluetooth: hci0: command 0x0c03 tx timeout`
- **Suggested first step:** The controller stopped answering HCI commands. Check the adapter firmware and USB power management (try a different port, 'usbcore.autosuspend=-1'), then reload the driver.

### 2. HCI opcode failed (1 occurrence)

- **Rule:** `hci_opcode_failed`
- **Category:** `hci`
- **Severity:** ERROR
- **First seen:** `[14.901122] Bluetooth: hci0: Opcode 0x0c03 failed: -110`
- **Suggested first step:** A specific HCI command was rejected or timed out (-110 means timeout). Note the opcode and compare it with the Bluetooth specification and the vendor firmware notes.

### 3. Firmware load failure (1 occurrence)

- **Rule:** `firmware_load_failure`
- **Category:** `firmware`
- **Severity:** ERROR
- **First seen:** `[4.220114] Bluetooth: hci0: Direct firmware load for intel/ibt-19-0-4.sfi failed with error -2`
- **Suggested first step:** The kernel could not load adapter firmware. Install or update 'linux-firmware' and check the file named in the message exists under /lib/firmware.

### 4. Controller reset or hardware error (2 occurrences)

- **Rule:** `controller_reset`
- **Category:** `controller`
- **Severity:** WARNING
- **First seen:** `[20.004455] Bluetooth: hci0: Retrying controller reset`
- **Suggested first step:** The controller was reset or reported a hardware error. This is often recovery from an earlier failure: look at the entries just before it.

## Most repeated problems

- 1 x ERROR: `hci0: Direct firmware load for intel/ibt-<N>-<N>-<N>.sfi failed with error -<N>`
- 1 x ERROR: `hci0: Opcode <HEX> failed: -<N>`
- 1 x WARNING: `hci0: Retrying controller reset`
- 1 x WARNING: `hci0: Warning: firmware version is older than expected`
- 1 x ERROR: `hci0: command <HEX> tx timeout`

## First 3 error entries

- `[4.220114] Bluetooth: hci0: Direct firmware load for intel/ibt-19-0-4.sfi failed with error -2`
- `[12.883301] Bluetooth: hci0: command 0x0c03 tx timeout`
- `[14.901122] Bluetooth: hci0: Opcode 0x0c03 failed: -110`
