"""Tests for src/detectors.py."""

from pathlib import Path

import pytest

from src.detectors import DEFAULT_RULES, Finding, Rule, detect_failures
from src.parser import parse_line
from src.reader import read_log_file

SAMPLE_DIR = Path(__file__).resolve().parent.parent / "sample_logs"


def _entries(*lines):
    return [parse_line(line) for line in lines]


def _names(findings):
    return [f.rule.name for f in findings]


@pytest.mark.parametrize(
    "line, rule_name",
    [
        ("[ 12.8] Bluetooth: hci0: command 0x0c03 tx timeout", "hci_command_timeout"),
        ("[ 14.9] Bluetooth: hci0: Opcode 0x0c03 failed: -110", "hci_opcode_failed"),
        (
            "[ 4.2] Bluetooth: hci0: Direct firmware load for intel/x.sfi failed with error -2",
            "firmware_load_failure",
        ),
        ("Dec 09 06:43:05 fedora bluetoothd[1]: connect error: Connection refused (111)",
         "connection_refused"),
        ("Dec 09 06:44:02 fedora bluetoothd[1]: Retrying pairing with AA:BB:CC:DD:EE:FF",
         "pairing_problem"),
        ("Dec 09 06:42:10 fedora bluetoothd[1]: Failed to set mode: Failed (0x03)",
         "set_mode_failed"),
        ("[ 5.0] Bluetooth: hci0: rfkill: Bluetooth soft blocked", "rfkill_blocked"),
        ("Dec 09 06:00:00 fedora bluetoothd[1]: No default controller available",
         "no_adapter"),
        ("[ 20.0] Bluetooth: hci0: Retrying controller reset", "controller_reset"),
    ],
)
def test_each_default_rule_detects_its_failure(line, rule_name):
    findings = detect_failures(_entries(line))

    assert rule_name in _names(findings)


def test_healthy_lines_produce_no_findings():
    entries = _entries(
        "[ 3.5] Bluetooth: Core ver 2.22",
        "Dec 09 06:43:40 fedora bluetoothd[1]: Device AA:BB:CC:DD:EE:FF connected",
    )

    assert detect_failures(entries) == []


def test_empty_input_gives_empty_result():
    assert detect_failures([]) == []


def test_finding_counts_and_keeps_all_matching_entries():
    entries = _entries(
        "[ 1.0] Bluetooth: hci0: command 0x0c03 tx timeout",
        "[ 2.0] Bluetooth: Core ver 2.22",
        "[ 3.0] Bluetooth: hci0: command 0x1005 tx timeout",
    )

    (finding,) = detect_failures(entries)

    assert isinstance(finding, Finding)
    assert finding.count == 2
    assert finding.first.timestamp == "1.0"
    assert [e.timestamp for e in finding.entries] == ["1.0", "3.0"]


def test_one_entry_can_match_several_rules():
    entries = _entries("[ 4.2] Bluetooth: hci0: firmware failed, retrying controller reset")

    assert {"firmware_load_failure", "controller_reset"} <= set(_names(detect_failures(entries)))


def test_matching_is_case_insensitive():
    findings = detect_failures(_entries("[ 1.0] Bluetooth: HCI0: COMMAND 0X0C03 TX TIMEOUT"))

    assert _names(findings) == ["hci_command_timeout"]


def test_accepts_a_generator():
    gen = (e for e in _entries("[ 1.0] Bluetooth: hci0: command 0x0c03 tx timeout"))

    assert _names(detect_failures(gen)) == ["hci_command_timeout"]


def test_custom_rules_replace_the_defaults():
    import re

    custom = Rule("demo", "Demo", re.compile("hello"), "say hi")
    entries = _entries(
        "[ 1.0] Bluetooth: hello world",
        "[ 2.0] Bluetooth: hci0: command 0x0c03 tx timeout",
    )

    assert _names(detect_failures(entries, rules=[custom])) == ["demo"]


def test_default_rules_are_well_formed():
    names = [rule.name for rule in DEFAULT_RULES]

    assert len(names) == len(set(names)), "rule names must be unique"
    assert all(rule.title and rule.advice for rule in DEFAULT_RULES)


def test_findings_follow_rule_order():
    entries = _entries(
        "[ 1.0] Bluetooth: hci0: Retrying controller reset",
        "[ 2.0] Bluetooth: hci0: command 0x0c03 tx timeout",
    )
    order = [rule.name for rule in DEFAULT_RULES]

    names = _names(detect_failures(entries))

    assert names == sorted(names, key=order.index)


def test_dmesg_sample_log_findings():
    findings = detect_failures(read_log_file(SAMPLE_DIR / "dmesg_sample.log"))

    assert _names(findings) == [
        "hci_command_timeout",
        "hci_opcode_failed",
        "firmware_load_failure",
        "controller_reset",
    ]
    assert findings[-1].count == 2  # "Retrying controller reset" and "... complete"


def test_journal_sample_log_findings():
    findings = detect_failures(read_log_file(SAMPLE_DIR / "journal_sample.log"))

    assert _names(findings) == [
        "connection_refused",
        "pairing_problem",
        "set_mode_failed",
    ]


# --- rules grounded in the real kernel and BlueZ message wording ---------------
#
# The wording below comes from the source of the Linux kernel Bluetooth code
# (net/bluetooth, drivers/bluetooth; checked at torvalds/linux c7e6e95) and of
# BlueZ (bluez/bluez 7059c22). Printf placeholders (%d, %p, %pMR ...) are filled
# with sample values, so these are *constructed from the real format strings*,
# not captured logs.

REAL_MESSAGE_CASES = [
    # (line, the rule that must fire)
    ("[ 12.9] Bluetooth: hci0: command tx timeout", "hci_command_timeout"),
    ("[ 20.1] Bluetooth: hci0: link tx timeout", "hci_link_tx_timeout"),
    ("[ 20.2] Bluetooth: hci0: killing stalled connection AA:BB:CC:DD:EE:FF", "hci_link_tx_timeout"),
    ("[ 30.0] Bluetooth: hci0: Controller not accepting commands anymore: ncmd = 0",
     "controller_not_accepting_commands"),
    ("[ 31.0] Bluetooth: hci0: Frame reassembly failed (-84)", "hci_frame_reassembly_failed"),
    ("[ 32.0] Bluetooth: hci0: unexpected event for opcode 0x0c03", "hci_unexpected_event"),
    ("[ 33.0] Bluetooth: hci0: urb ffff9c6f4d3a1b00 failed to resubmit (-19)", "usb_transport_error"),
    ("[ 34.0] Bluetooth: hci0: ACL packet for unknown connection handle 3", "acl_unknown_handle"),
    ("[ 34.1] Bluetooth: hci0: ISO packet for unknown connection handle 5", "acl_unknown_handle"),
    ("Dec 09 06:50:00 fedora bluetoothd[1]: a2dp-sink profile connect failed for "
     "AA:BB:CC:DD:EE:FF: Protocol not available", "profile_connect_failed"),
    ("[ 35.0] Bluetooth: Dropping L2CAP data: receive buffer overflow", "l2cap_data_error"),
    ("[ 35.1] Bluetooth: No credits to receive LE L2CAP data", "l2cap_data_error"),
    ("[ 36.0] Bluetooth: hci0: Firmware loading timeout", "firmware_load_failure"),
    ("[ 37.0] Bluetooth: hci0: Device boot timeout", "firmware_load_failure"),
    ("[ 38.0] Bluetooth: hci0: Firmware request timeout", "firmware_load_failure"),
    ("[ 38.1] Bluetooth: hci0: FW Download Timeout. offset: 5", "firmware_load_failure"),
    ("[ 38.2] Bluetooth: Helper download poll status timeout @ 5", "firmware_load_failure"),
    ("[ 39.0] Bluetooth: hci0: Reset timeout", "controller_reset_failed"),
    ("[ 39.1] Bluetooth: hci0: HCI reset during shutdown failed", "controller_reset_failed"),
    ("[ 39.2] Bluetooth: hci0: Failed to reset (-110)", "controller_reset_failed"),
    ("[ 39.3] Bluetooth: hci0: Intel Soft Reset failed (-110)", "controller_reset_failed"),
    ("[ 40.0] Bluetooth: hci0: Execution of wmt command timed out", "vendor_command_failed"),
    ("[ 40.1] Bluetooth: hci0: Failed to send wmt func ctrl (-110)", "vendor_command_failed"),
    ("[ 40.2] Bluetooth: hci0: Failed to send wmt patch dwnld (-110)", "vendor_command_failed"),
    ("[ 40.3] Bluetooth: hci0: Device d0 move timeout", "vendor_command_failed"),
]


@pytest.mark.parametrize("line, rule_name", REAL_MESSAGE_CASES)
def test_real_kernel_and_bluez_messages_are_detected(line, rule_name):
    assert rule_name in _names(detect_failures(_entries(line)))


@pytest.mark.parametrize(
    "line",
    [
        "[ 3.5] Bluetooth: Core ver 2.22",
        "[ 3.6] Bluetooth: L2CAP socket layer initialized",
        "[ 3.7] Bluetooth: hci0: Waiting for firmware download to complete",
        "[ 3.8] Bluetooth: hci0: Firmware loaded in 1696116 usecs",
        "[ 3.9] Bluetooth: hci0: Found device firmware: intel/ibt-0040-4150.sfi",
        "[ 4.0] Bluetooth: hci0: Minimum firmware build 1 week 10 2014",
        "[ 4.1] Bluetooth: hci0: link established",
        "Dec 09 06:50:00 fedora bluetoothd[1]: a2dp-sink connected to AA:BB:CC:DD:EE:FF",
        "Dec 09 06:50:01 fedora bluetoothd[1]: Endpoint registered: sender=:1.50 path=/MediaEndpoint/A2DPSource",
        "[ 4.2] Bluetooth: hci0: Opcode 0x0c03 completed",
        "[ 4.3] Bluetooth: hci0: Reset completed",
        "[ 4.4] Bluetooth: hci0: reset the device",
    ],
)
def test_ordinary_messages_do_not_trigger_the_new_rules(line):
    assert detect_failures(_entries(line)) == []


def test_link_timeout_is_not_reported_as_a_command_timeout():
    findings = detect_failures(_entries("[ 1.0] Bluetooth: hci0: link tx timeout"))

    assert _names(findings) == ["hci_link_tx_timeout"]


def test_a_command_timeout_is_not_also_a_vendor_timeout():
    findings = detect_failures(_entries("[ 1.0] Bluetooth: hci0: command 0x0c03 tx timeout"))

    assert _names(findings) == ["hci_command_timeout"]


def test_a_plain_reset_event_is_only_a_warning_and_a_failed_reset_is_an_error():
    plain = detect_failures(_entries("[ 1.0] Bluetooth: hci0: Controller reset"))
    failed = detect_failures(_entries("[ 2.0] Bluetooth: hci0: HCI reset during shutdown failed"))

    assert _names(plain) == ["controller_reset"]
    assert plain[0].rule.severity.value == "WARNING"
    assert _names(failed) == ["controller_reset_failed"]
    assert failed[0].rule.severity.value == "ERROR"


def test_the_original_rules_keep_their_position_so_finding_order_is_stable():
    assert [r.name for r in DEFAULT_RULES][:9] == [
        "hci_command_timeout", "hci_opcode_failed", "firmware_load_failure",
        "connection_refused", "pairing_problem", "set_mode_failed", "rfkill_blocked",
        "no_adapter", "controller_reset",
    ]


def test_rule_names_are_unique():
    names = [r.name for r in DEFAULT_RULES]

    assert len(names) == len(set(names))


def test_new_rules_are_linear_time_on_hostile_input():
    # A long line full of the keywords must not take noticeable time (ReDoS guard).
    import time

    nasty = "firmware reset failed urb failed to resubmit " * 20000
    start = time.perf_counter()
    detect_failures(_entries("[ 1.0] Bluetooth: " + nasty[:200_000]))

    assert time.perf_counter() - start < 2.0


# --- BlueZ pairing and connection results (wording from bluez src/device.c) ---------
#
# device.c turns the controller's connect/pair status into these exact D-Bus errors and
# messages, which end up in the journal of bluetoothd and of desktop applications.


@pytest.mark.parametrize("line", [
    "Dec 09 06:50:00 fedora gnome-shell[1]: GDBus.Error:org.bluez.Error.AuthenticationFailed: Authentication Failed",
    "Dec 09 06:50:00 fedora bluetoothd[1]: Authentication Timeout",
    "Dec 09 06:50:00 fedora bluetoothd[1]: Authentication Rejected",
    "Dec 09 06:50:00 fedora bluetoothd[1]: src/device.c:device_bonding_failed() Failed requesting authentication",
    "Dec 09 06:50:00 fedora bluetoothd[1]: org.bluez.Error.AuthenticationTimeout",
])
def test_pairing_problem_covers_the_bluez_authentication_results(line):
    assert _names(detect_failures(_entries(line))) == ["pairing_problem"]


def test_a_user_cancelled_pairing_is_not_reported_as_a_problem():
    line = "Dec 09 06:50:00 fedora bluetoothd[1]: Authentication Canceled"

    assert detect_failures(_entries(line)) == []


@pytest.mark.parametrize("line", [
    "Dec 09 06:51:00 fedora gnome-shell[1]: GDBus.Error:org.bluez.Error.ConnectionAttemptFailed: Page Timeout",
    "Dec 09 06:51:00 fedora bluetoothd[1]: Page Timeout",
])
def test_page_timeout_is_detected_as_a_connection_error(line):
    findings = detect_failures(_entries(line))

    assert _names(findings) == ["page_timeout"]
    assert findings[0].rule.category == "connection"
    assert findings[0].rule.severity.value == "ERROR"


def test_a_page_timeout_is_not_also_a_pairing_problem():
    line = "Dec 09 06:51:00 fedora bluetoothd[1]: Page Timeout"

    assert "pairing_problem" not in _names(detect_failures(_entries(line)))


def test_new_rules_are_appended_so_existing_finding_order_is_unchanged():
    names = [r.name for r in DEFAULT_RULES]

    assert names[names.index("vendor_command_failed") + 1:] == [
        "page_timeout", "vendor_setup_failed", "hci_malformed_data", "scan_or_advertising_failed",
        "soc_setup_failed",
    ]


# --- failure families from the kernel source (net/bluetooth, drivers/bluetooth) ------
#
# Each line below is a real kernel format string with its placeholders filled in
# ("Reading Intel device address failed (%d)" -> "... (-5)"). They are not captured logs.


def _kernel(message, prefix="[ 9.0] Bluetooth: hci0: "):
    return prefix + message


@pytest.mark.parametrize("message", [
    "Reading Intel device address failed (-5)",
    "Entering manufacturer mode failed (-110)",
    "Intel Read Version command failed (-110)",
    "sending Intel patch command (0xfc8e) failed (-5)",
    "Failed to send Intel SAR Enable (-22)",
    "Failed to load Intel DDC file intel/ibt-19-0-4.ddc (-2)",
    "BCM: Reading local name failed (-5)",
    "BCM: Read verbose config info failed (-5)",
    "BCM92035 command failed (-5)",
    "CSR: Local version failed (-5)",
    "changing Marvell device address failed (-5)",
    "QCA Change address command failed (-110)",
])
def test_vendor_setup_failures_are_detected(message):
    findings = detect_failures(_entries(_kernel(message)))

    assert _names(findings) == ["vendor_setup_failed"]
    assert findings[0].rule.category == "controller"
    assert findings[0].rule.severity.value == "ERROR"


@pytest.mark.parametrize("message", [
    "Reading QCA version information failed (-110)",
    "QCA Wrong packet received 3 5",
    "QCA TLV with error stat 0x1 rtype 0x2",
    "QCA preshutdown_cmd failed (-110)",
    "changing Mediatek device address failed (-5)",
    "Failed to power on data RAM (-110)",
    "Failed to query CBMCU patch status (-110)",
    "Failed to download CBMCU section 2 (-5)",
    "Unexpected CBMCU patch status (0x3)",
    "Failed to get device id (-5)",
    "Unsupported hardware variant (0x7922)",
])
def test_qualcomm_and_mediatek_setup_failures_are_detected(message):
    findings = detect_failures(_entries(_kernel(message)))

    assert _names(findings) == ["soc_setup_failed"]
    assert findings[0].rule.category == "controller"
    assert findings[0].rule.severity.value == "ERROR"


@pytest.mark.parametrize("message", [
    "QCA Failed to request file: qca/rampatch_00130302.bin (-2)",  # firmware rule's job
    "QCA setup on UART is completed", "QCA Product ID   :0x00000010",
    "Mediatek firmware version: 1.2.3",
])
def test_soc_rule_ignores_healthy_lines_and_firmware_files(message):
    assert "soc_setup_failed" not in _names(detect_failures(_entries(_kernel(message))))


@pytest.mark.parametrize("message", [
    "BCM: Reset failed (-110)", "Intel Soft Reset failed (-110)", "Failed to send Intel Reset command",
])
def test_a_failed_reset_is_reported_once_by_the_reset_rule(message):
    assert _names(detect_failures(_entries(_kernel(message)))) == ["controller_reset_failed"]


@pytest.mark.parametrize("message", [
    "Direct firmware load for intel/ibt-19-0-4.sfi failed with error -2",  # firmware rule's job
    "Intel firmware version: 0xa1 build 5",
    "BCM: features 0x2f",
    "Bluetooth: Intel Bluetooth firmware patch completed",
    "CSR: Unbranded CSR clone detected; adding workarounds",
])
def test_vendor_setup_rule_ignores_healthy_lines_and_leaves_firmware_files_to_their_rule(message):
    assert "vendor_setup_failed" not in _names(detect_failures(_entries(_kernel(message))))


@pytest.mark.parametrize("message", [
    "Malformed Event: 0x3e",
    "Malformed LE Event: 0x0a",
    "Malformed Command Complete: 0x0c03",
    "unexpected cc 0x0c03 length: 3 < 4",
    "Unexpected cc 0x0c03 with no status",
    "unexpected subevent 0x0a length: 2 > 1",
    "last event is not cmd complete (0x0e)",
    "Received unexpected HCI Event 0x0e",
    "Invalid response length for 0x0c03: 2",
    "corrupted ACL packet",
    "corrupted SCO packet",
    "ACL packet too small",
])
def test_malformed_hci_data_is_detected(message):
    findings = detect_failures(_entries(_kernel(message)))

    assert _names(findings) == ["hci_malformed_data"]
    assert findings[0].rule.severity.value == "WARNING"


@pytest.mark.parametrize("message", [
    "failed to disable LE scan: -110",
    "failed to reenable ADV: -16",
    "Unable to disable scanning: -110",
    "Unable to add to allow list: -22",
    "Unable to set privacy mode: -22",
    "Unable to enable LL privacy: -110",
    "start background scanning failed: -110",
    "Pause advertising failed: -110",
    "inquiry failed: status 0x0c",
    "Failed to cancel inquiry -110",
])
def test_scan_and_advertising_failures_are_detected(message):
    assert _names(detect_failures(_entries(_kernel(message)))) == ["scan_or_advertising_failed"]


@pytest.mark.parametrize("message, rule", [
    ("Failed usb_autopm_get_interface: -19", "usb_transport_error"),
    ("set USB alt:(1) failed!", "usb_transport_error"),
    ("failed to set interface 0, alt 0 -110", "usb_transport_error"),
    ("urb 00000000deadbeef submission failed (-19)", "usb_transport_error"),
    ("failed to request rampatch file: qca/rampatch_usb_00130200.bin (-2)", "firmware_load_failure"),
    ("failed to request NVM file: qca/nvm_usb_00130200.bin (-2)", "firmware_load_failure"),
    ("rampatch file version did not match with firmware", "firmware_load_failure"),
    ("BCM: Patch is corrupted", "firmware_load_failure"),
    ("QCA Failed to request file: qca/rampatch_00130302.bin (-2)", "firmware_load_failure"),
    ("Firmware too small: 12 bytes, need at least 16", "firmware_load_failure"),
    ("Firmware declares no sections", "firmware_load_failure"),
    ("Firmware section 3 out of bounds: offset=9, size=4, fw_size=8", "firmware_load_failure"),
    ("CBMCU firmware has no Phase 1 section", "firmware_load_failure"),
    ("Invalid size of firmware file (1048577)", "firmware_load_failure"),
    ("Remote and local public keys are identical", "pairing_problem"),
    ("failed to fall back to legacy SMP", "pairing_problem"),
    ("Unexpected SMP Pairing Confirm", "pairing_problem"),
    ("Timeout (5000 ms)  on alive interrupt, alive context: 1", "vendor_command_failed"),
])
def test_extended_rules_detect_their_kernel_messages(message, rule):
    assert rule in _names(detect_failures(_entries(_kernel(message))))


def test_new_rules_do_not_fire_on_the_existing_sample_logs():
    new = {"vendor_setup_failed", "hci_malformed_data", "scan_or_advertising_failed", "soc_setup_failed"}
    for name in ("dmesg_sample.log", "journal_sample.log"):
        findings = detect_failures(read_log_file(SAMPLE_DIR / name))

        assert not new & set(_names(findings)), name
