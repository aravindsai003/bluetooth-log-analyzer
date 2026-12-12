"""Tests for src/collector.py and the live-source options of the CLI.

subprocess.run is replaced with a fake, so no real journalctl or dmesg runs.
"""

import subprocess

import pytest

from src import analyzer, collector
from src.analyzer import EXIT_ERROR, EXIT_FINDINGS, EXIT_OK, main
from src.collector import CollectorError, collect_dmesg, collect_journal


class FakeRun:
    """Callable that records its arguments and returns a canned result."""

    def __init__(self, stdout="", stderr="", returncode=0, raises=None):
        self.stdout, self.stderr, self.returncode, self.raises = stdout, stderr, returncode, raises
        self.calls = []

    def __call__(self, command, **kwargs):
        self.calls.append((command, kwargs))
        if self.raises is not None:
            raise self.raises
        return subprocess.CompletedProcess(command, self.returncode, self.stdout, self.stderr)


@pytest.fixture
def fake_run(monkeypatch):
    def install(**kwargs):
        fake = FakeRun(**kwargs)
        monkeypatch.setattr(collector.subprocess, "run", fake)
        return fake

    return install


JOURNAL_OUTPUT = (
    '{"PRIORITY":"3","SYSLOG_IDENTIFIER":"bluetoothd","_HOSTNAME":"fedora",'
    '"MESSAGE":"Failed to set mode: Failed (0x03)","__REALTIME_TIMESTAMP":"1765329600000000"}\n'
    '{"PRIORITY":"6","SYSLOG_IDENTIFIER":"bluetoothd","_HOSTNAME":"fedora",'
    '"MESSAGE":"Bluetooth daemon 5.79","__REALTIME_TIMESTAMP":"1765329601000000"}\n'
)

DMESG_OUTPUT = (
    "kern  :info  : [    1.000000] Linux version 6.0\n"
    "kern  :info  : [    3.512345] Bluetooth: Core ver 2.22\n"
    "kern  :info  : [    4.000000] usb 1-1: new device\n"
    "kern  :err   : [   12.883301] Bluetooth: hci0: command 0x0c03 tx timeout\n"
    "kern  :err   : [   13.000000] btusb 1-1:1.0: probe failed\n"
    "kern  :info  : [   14.000000] hci1: something\n"
)


# --- collect_journal -------------------------------------------------------

def test_collect_journal_builds_a_safe_command(fake_run):
    fake = fake_run(stdout=JOURNAL_OUTPUT)

    lines = collect_journal()

    command, kwargs = fake.calls[0]
    assert command == ["journalctl", "-u", "bluetooth", "--no-pager", "-o", "json"]
    assert kwargs["timeout"] == collector.DEFAULT_TIMEOUT_SECONDS
    assert "shell" not in kwargs  # never run through a shell
    assert len(lines) == 2


def test_collect_journal_with_unit_and_since(fake_run):
    fake = fake_run(stdout="")

    collect_journal(unit="bluetooth.service", since="1 hour ago")

    command = fake.calls[0][0]
    assert command[2] == "bluetooth.service"
    assert command[-2:] == ["--since", "1 hour ago"]


@pytest.mark.parametrize(
    "unit", ["", "--all", "-u x", "a b", "x;rm -rf /", "$(id)", "a\nb", "bluetooth\n"]
)
def test_invalid_unit_names_are_rejected_before_running(unit, fake_run):
    fake = fake_run()

    with pytest.raises(CollectorError, match="Invalid unit"):
        collect_journal(unit=unit)

    assert fake.calls == []


@pytest.mark.parametrize(
    "since", ["", "--output=x", "-1 day", "today; reboot", "$(id)", "a\nb", "today\n"]
)
def test_invalid_since_values_are_rejected_before_running(since, fake_run):
    fake = fake_run()

    with pytest.raises(CollectorError, match="Invalid --since"):
        collect_journal(since=since)

    assert fake.calls == []


@pytest.mark.parametrize("since", ["today", "yesterday", "1 hour ago", "2026-12-10 06:00:00"])
def test_valid_since_values_are_accepted(since, fake_run):
    fake_run(stdout="")

    assert collect_journal(since=since) == []


def test_journalctl_marker_lines_are_not_log_entries(fake_run):
    fake_run(
        stdout="-- No entries --\n"
        "-- Boot 1a2b3c --\n"
        "2026-12-10T06:42:11+0530 fedora bluetoothd[1]: Bluetooth daemon 5.79\n"
    )

    lines = collect_journal()

    assert len(lines) == 1
    assert "bluetoothd" in lines[0]


def test_cli_with_only_a_no_entries_marker_reports_zero_entries(fake_run, capsys):
    fake_run(stdout="-- No entries --\n")

    code = main(["--journal"])

    assert code == EXIT_OK
    assert "- **Entries analysed:** 0" in capsys.readouterr().out


# --- collect_dmesg ---------------------------------------------------------

def test_collect_dmesg_keeps_only_bluetooth_lines(fake_run):
    fake = fake_run(stdout=DMESG_OUTPUT)

    lines = collect_dmesg()

    assert fake.calls[0][0] == ["dmesg", "--decode"]
    assert [line.split("] ", 1)[1] for line in lines] == [
        "Bluetooth: Core ver 2.22",
        "Bluetooth: hci0: command 0x0c03 tx timeout",
        "btusb 1-1:1.0: probe failed",
        "hci1: something",
    ]


# --- error handling --------------------------------------------------------

def test_missing_command(fake_run):
    fake_run(raises=FileNotFoundError())

    with pytest.raises(CollectorError, match="Command not found: journalctl"):
        collect_journal()


def test_timeout(fake_run):
    fake_run(raises=subprocess.TimeoutExpired(cmd="dmesg", timeout=30))

    with pytest.raises(CollectorError, match="did not finish within 30 seconds"):
        collect_dmesg()


def test_other_os_errors(fake_run):
    fake_run(raises=PermissionError("denied"))

    with pytest.raises(CollectorError, match="Cannot run dmesg"):
        collect_dmesg()


def test_nonzero_exit_includes_stderr(fake_run):
    fake_run(returncode=1, stderr="Unit nope.service not found.\n")

    with pytest.raises(CollectorError, match="journalctl failed: Unit nope.service not found"):
        collect_journal()


def test_nonzero_exit_without_stderr(fake_run):
    fake_run(returncode=3)

    with pytest.raises(CollectorError, match="exit status 3"):
        collect_dmesg()


def test_permission_error_adds_a_sudo_hint(fake_run):
    fake_run(returncode=1, stderr="dmesg: read kernel buffer failed: Operation not permitted\n")

    with pytest.raises(CollectorError, match="try running with sudo"):
        collect_dmesg()


def test_journalctl_permission_notice_with_no_output_is_an_error(fake_run):
    fake_run(returncode=0, stderr="No journal files were opened due to insufficient permissions.")

    with pytest.raises(CollectorError, match="sudo"):
        collect_journal()


# --- CLI integration -------------------------------------------------------

def test_cli_journal_source(fake_run, capsys):
    fake_run(stdout=JOURNAL_OUTPUT)

    code = main(["--journal", "--fail-on-findings"])
    out = capsys.readouterr().out

    assert code == EXIT_FINDINGS
    assert "- **Source:** `journalctl -u bluetooth`" in out
    assert "Adapter mode change failed" in out


def test_cli_journal_uses_the_real_priority_not_keywords(fake_run, capsys):
    # The text says "failed", but journald recorded it as info (PRIORITY 6).
    fake_run(
        stdout='{"PRIORITY":"6","SYSLOG_IDENTIFIER":"bluetoothd",'
        '"MESSAGE":"connect failed, handled by retry"}\n'
    )

    main(["--journal"])
    out = capsys.readouterr().out

    assert "| ERROR | 0 |" in out
    assert "| INFO | 1 |" in out


def test_cli_journal_passes_unit_and_since(fake_run, capsys):
    fake = fake_run(stdout="")

    main(["--journal", "--unit", "bluetooth.service", "--since", "today"])

    command = fake.calls[0][0]
    assert command[2] == "bluetooth.service"
    assert command[-2:] == ["--since", "today"]
    capsys.readouterr()


def test_cli_dmesg_source(fake_run, capsys):
    fake_run(stdout=DMESG_OUTPUT)

    code = main(["--dmesg"])
    out = capsys.readouterr().out

    assert code == EXIT_OK
    assert "dmesg (Bluetooth lines)" in out
    assert "HCI command timeout" in out


def test_cli_collector_failure_gives_exit_2(fake_run, capsys):
    fake_run(raises=FileNotFoundError())

    code = main(["--journal"])
    captured = capsys.readouterr()

    assert code == EXIT_ERROR
    assert captured.err.startswith("error: Command not found")
    assert captured.out == ""


def test_cli_invalid_since_gives_exit_2(fake_run, capsys):
    fake = fake_run()

    # "--since=--bad" passes argparse (the "=" form), so the collector's own
    # validation is what rejects it.
    code = main(["--journal", "--since=--bad"])

    assert code == EXIT_ERROR
    assert "Invalid --since" in capsys.readouterr().err
    assert fake.calls == []


def test_cli_argparse_also_refuses_option_like_values(capsys):
    with pytest.raises(SystemExit) as info:
        main(["--journal", "--since", "--bad"])

    assert info.value.code == 2
    capsys.readouterr()


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["--journal", "--dmesg"],
        ["some.log", "--journal"],
        ["some.log", "--dmesg"],
        ["some.log", "--since", "today"],
        ["--dmesg", "--unit", "bluetooth"],
    ],
)
def test_cli_rejects_bad_source_combinations(argv, capsys):
    with pytest.raises(SystemExit) as info:
        main(argv)

    assert info.value.code == 2
    assert "error" in capsys.readouterr().err.lower()


def test_analyzer_module_exposes_collector_functions():
    # The CLI imports these names; this guards against accidental renames.
    assert analyzer.collect_journal is collector.collect_journal
    assert analyzer.collect_dmesg is collector.collect_dmesg
