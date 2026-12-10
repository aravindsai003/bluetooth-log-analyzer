"""Tests for src/report.py."""

from datetime import datetime
from pathlib import Path

import pytest

from src.detectors import detect_failures
from src.parser import parse_line
from src.reader import read_log_file
from src.report import (
    ReportWriteError,
    default_report_path,
    render_report,
    write_report,
)
from src.stats import summarize

SAMPLE_DIR = Path(__file__).resolve().parent.parent / "sample_logs"
FIXED_TIME = datetime(2026, 12, 10, 7, 30, 15)


def _build(lines, **kwargs):
    entries = [parse_line(line) for line in lines]
    return render_report(
        entries, detect_failures(entries), summarize(entries), "test.log", **kwargs
    )


def _sample_report(name, **kwargs):
    entries = read_log_file(SAMPLE_DIR / name)
    return render_report(
        entries, detect_failures(entries), summarize(entries), name, **kwargs
    )


# --- render_report ---------------------------------------------------------

def test_report_has_all_main_sections_for_dmesg_sample():
    report = _sample_report("dmesg_sample.log", generated_at=FIXED_TIME)

    assert report.startswith("# Bluetooth Log Analysis Report")
    assert "- **Source:** `dmesg_sample.log`" in report
    assert "- **Generated:** 2026-12-10 07:30:15" in report
    assert "- **Entries analysed:** 12" in report
    assert "## Summary" in report
    assert "| ERROR | 3 |" in report
    assert "## Detected failures" in report
    assert "### 1. HCI command timeout (1 occurrence)" in report
    assert "### 4. Controller reset or hardware error (2 occurrences)" in report
    assert "Suggested first step" in report
    assert "## Most repeated problems" in report
    assert "## First 3 error entries" in report
    assert report.endswith("\n") and not report.endswith("\n\n")


def test_generated_line_is_omitted_without_a_time():
    assert "Generated" not in _build(["[ 1.0] Bluetooth: Core ver 2.22"])


def test_healthy_log_reports_no_failures():
    report = _build(["[ 1.0] Bluetooth: Core ver 2.22"])

    assert "No known Bluetooth failure patterns were detected." in report
    assert "## First" not in report
    assert "## Most repeated problems" not in report


def test_empty_log_still_renders():
    report = _build([])

    assert "- **Entries analysed:** 0" in report
    assert "Time span" not in report
    assert "No known Bluetooth failure patterns were detected." in report


def test_mac_addresses_are_redacted_by_default():
    report = _sample_report("journal_sample.log")

    assert "AA:BB:CC:DD:EE:FF" not in report
    assert "<MAC>" in report


def test_redaction_can_be_turned_off():
    report = _sample_report("journal_sample.log", redact=False)

    assert "AA:BB:CC:DD:EE:FF" in report


def test_backticks_in_messages_cannot_break_markdown():
    report = _build(["[ 1.0] Bluetooth: error `rm -rf` here"])

    assert "error 'rm -rf' here" in report


def test_max_errors_limits_the_list():
    lines = [f"[ {i}.0] Bluetooth: error number {i}" for i in range(5)]

    assert "## First 2 error entries" in _build(lines, max_errors=2)
    assert "## First" not in _build(lines, max_errors=0)


# --- default_report_path ---------------------------------------------------

def test_default_report_path_format():
    path = default_report_path("sample_logs/my log (1).txt", now=FIXED_TIME)

    # Spaces and parentheses become "_"; the extension is replaced by ".md".
    assert path == Path("reports/report_my_log__1__20261210-073015.md")


def test_default_report_path_custom_directory_and_empty_name():
    path = default_report_path("", directory="out", now=FIXED_TIME)

    assert path == Path("out/report_log_20261210-073015.md")


# --- write_report ----------------------------------------------------------

def test_write_report_creates_folders_and_file(tmp_path):
    target = tmp_path / "deep" / "er" / "r.md"

    written = write_report("hello\n", target)

    assert written == target
    assert target.read_text(encoding="utf-8") == "hello\n"


def test_write_report_overwrites_existing_file(tmp_path):
    target = tmp_path / "r.md"
    target.write_text("old")

    write_report("new", target)

    assert target.read_text() == "new"


def test_write_report_wraps_os_errors(tmp_path):
    blocker = tmp_path / "plain_file"
    blocker.write_text("x")

    with pytest.raises(ReportWriteError) as info:
        write_report("data", blocker / "r.md")  # parent is a file, not a folder

    assert isinstance(info.value.__cause__, OSError)
