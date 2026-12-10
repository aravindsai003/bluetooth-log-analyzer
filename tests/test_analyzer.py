"""Tests for src/analyzer.py (pipeline and command-line interface)."""

import subprocess
import sys
from pathlib import Path

import pytest

from src.analyzer import (
    EXIT_ERROR,
    EXIT_FINDINGS,
    EXIT_OK,
    analyze_entries,
    analyze_file,
    main,
)
from src.parser import parse_line
from src.reader import LogReadError

ROOT = Path(__file__).resolve().parent.parent
SAMPLE_DIR = ROOT / "sample_logs"
DMESG = str(SAMPLE_DIR / "dmesg_sample.log")
JOURNAL = str(SAMPLE_DIR / "journal_sample.log")


# --- pipeline --------------------------------------------------------------

def test_analyze_file_combines_all_stages():
    result = analyze_file(DMESG)

    assert result.summary.total == 12
    assert len(result.entries) == 12
    assert [f.rule.name for f in result.findings][0] == "hci_command_timeout"


def test_analyze_file_missing_raises_log_read_error(tmp_path):
    with pytest.raises(LogReadError):
        analyze_file(tmp_path / "nope.log")


def test_analyze_entries_respects_top_n():
    entries = [parse_line(f"[ {i}.0] Bluetooth: error {'x' * i}") for i in range(1, 6)]

    assert len(analyze_entries(entries, top_n=2).summary.top_problems) == 2


# --- command line ----------------------------------------------------------

def test_prints_report_to_stdout(capsys):
    code = main([DMESG])
    out = capsys.readouterr().out

    assert code == EXIT_OK
    assert out.startswith("# Bluetooth Log Analysis Report")
    assert "dmesg_sample.log" in out
    assert "Generated" in out


def test_writes_report_to_file(tmp_path, capsys):
    target = tmp_path / "out" / "report.md"

    code = main([JOURNAL, "-o", str(target)])

    assert code == EXIT_OK
    assert "Report written to" in capsys.readouterr().out
    assert target.read_text(encoding="utf-8").startswith("# Bluetooth Log Analysis Report")


def test_macs_masked_by_default_and_visible_with_no_redact(capsys):
    main([JOURNAL])
    assert "AA:BB:CC:DD:EE:FF" not in capsys.readouterr().out

    main([JOURNAL, "--no-redact"])
    assert "AA:BB:CC:DD:EE:FF" in capsys.readouterr().out


def test_missing_file_gives_exit_2_and_stderr_message(tmp_path, capsys):
    code = main([str(tmp_path / "nope.log")])
    captured = capsys.readouterr()

    assert code == EXIT_ERROR
    assert captured.out == ""
    assert captured.err.startswith("error: Log file not found")


def test_unwritable_output_gives_exit_2(tmp_path, capsys):
    blocker = tmp_path / "plain_file"
    blocker.write_text("x")

    code = main([DMESG, "-o", str(blocker / "r.md")])

    assert code == EXIT_ERROR
    assert "error: Cannot write report" in capsys.readouterr().err


def test_fail_on_findings(tmp_path, capsys):
    healthy = tmp_path / "healthy.log"
    healthy.write_text("[ 1.0] Bluetooth: Core ver 2.22\n")

    assert main([DMESG, "--fail-on-findings"]) == EXIT_FINDINGS
    assert main([str(healthy), "--fail-on-findings"]) == EXIT_OK
    assert main([DMESG]) == EXIT_OK  # without the flag, findings do not fail
    capsys.readouterr()


def test_top_and_max_errors_options(capsys):
    main([DMESG, "--top", "0", "--max-errors", "0"])
    out = capsys.readouterr().out

    assert "## Most repeated problems" not in out
    assert "## First" not in out


@pytest.mark.parametrize("bad", ["-1", "abc"])
def test_invalid_numbers_are_rejected_by_argparse(bad, capsys):
    with pytest.raises(SystemExit) as info:
        main([DMESG, "--top", bad])

    assert info.value.code == 2
    assert "--top" in capsys.readouterr().err


def test_missing_argument_is_a_usage_error(capsys):
    with pytest.raises(SystemExit) as info:
        main([])

    assert info.value.code == 2


# --- real process, as a user would run it ----------------------------------

@pytest.mark.parametrize("module", ["src.analyzer", "src"])
def test_runs_as_a_module(module):
    completed = subprocess.run(
        [sys.executable, "-m", module, DMESG, "--fail-on-findings"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )

    assert completed.returncode == EXIT_FINDINGS
    assert "# Bluetooth Log Analysis Report" in completed.stdout
    assert completed.stderr == ""
