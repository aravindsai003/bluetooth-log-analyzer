"""Tests for src/reader.py.

pytest's ``tmp_path`` fixture gives every test its own empty temporary folder,
so these tests never touch real logs and never leave files behind.
"""

import os
from pathlib import Path

import pytest

from src.parser import Severity
from src.reader import LogReadError, read_log_file

SAMPLE_DIR = Path(__file__).resolve().parent.parent / "sample_logs"


# --- happy paths -----------------------------------------------------------

def test_reads_and_parses_a_file(tmp_path):
    log = tmp_path / "bt.log"
    log.write_text(
        "[   12.883301] Bluetooth: hci0: command 0x0c03 tx timeout\n"
        "[   13.000000] Bluetooth: Core ver 2.22\n"
    )

    entries = read_log_file(log)

    assert [e.severity for e in entries] == [Severity.ERROR, Severity.INFO]
    assert entries[0].source == "Bluetooth"


def test_accepts_a_string_path(tmp_path):
    log = tmp_path / "bt.log"
    log.write_text("[ 1.0] Bluetooth: Core ver 2.22\n")

    assert len(read_log_file(str(log))) == 1


def test_blank_lines_are_skipped(tmp_path):
    log = tmp_path / "bt.log"
    log.write_text("[ 1.0] Bluetooth: a\n\n   \n[ 2.0] Bluetooth: b\n")

    assert [e.message for e in read_log_file(log)] == ["a", "b"]


def test_empty_file_gives_empty_list(tmp_path):
    log = tmp_path / "empty.log"
    log.write_text("")

    assert read_log_file(log) == []


def test_reads_the_sample_logs():
    dmesg = read_log_file(SAMPLE_DIR / "dmesg_sample.log")
    journal = read_log_file(SAMPLE_DIR / "journal_sample.log")

    assert len(dmesg) == 12
    assert len(journal) == 11


def test_undecodable_bytes_are_replaced_not_fatal(tmp_path):
    log = tmp_path / "corrupt.log"
    # 0xff is never valid in UTF-8.
    log.write_bytes(b"[ 1.0] Bluetooth: bad byte \xff here\n[ 2.0] Bluetooth: ok\n")

    entries = read_log_file(log)

    assert len(entries) == 2
    assert "�" in entries[0].message


# --- error handling --------------------------------------------------------

def test_missing_file_raises_log_read_error(tmp_path):
    missing = tmp_path / "nope.log"

    with pytest.raises(LogReadError, match="not found"):
        read_log_file(missing)


def test_original_error_is_chained(tmp_path):
    with pytest.raises(LogReadError) as info:
        read_log_file(tmp_path / "nope.log")

    assert isinstance(info.value.__cause__, FileNotFoundError)


def test_directory_raises_log_read_error(tmp_path):
    with pytest.raises(LogReadError, match="directory"):
        read_log_file(tmp_path)


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="root ignores file permissions (and Windows has no geteuid)",
)
def test_unreadable_file_raises_log_read_error(tmp_path):
    log = tmp_path / "secret.log"
    log.write_text("[ 1.0] Bluetooth: hidden\n")
    log.chmod(0o000)
    try:
        with pytest.raises(LogReadError, match="Permission denied"):
            read_log_file(log)
    finally:
        log.chmod(0o644)  # let pytest clean the folder up


def test_path_through_a_file_raises_log_read_error(tmp_path):
    a_file = tmp_path / "plain.txt"
    a_file.write_text("x")

    # "plain.txt/inner.log" -> NotADirectoryError, a generic OSError.
    with pytest.raises(LogReadError):
        read_log_file(a_file / "inner.log")


def test_null_byte_in_path_raises_log_read_error():
    with pytest.raises(LogReadError):
        read_log_file("bad\0path.log")


def test_none_path_raises_log_read_error():
    with pytest.raises(LogReadError):
        read_log_file(None)
