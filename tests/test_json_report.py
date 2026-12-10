"""Tests for JSON output (render_json and the --format json option)."""

import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from src.analyzer import EXIT_FINDINGS, EXIT_OK, main
from src.detectors import detect_failures
from src.parser import parse_line
from src.reader import read_log_file
from src.report import render_json
from src.stats import summarize

ROOT = Path(__file__).resolve().parent.parent
SAMPLE_DIR = ROOT / "sample_logs"
FIXED_TIME = datetime(2026, 12, 10, 7, 30, 15)


def _sample(name, **kwargs):
    entries = read_log_file(SAMPLE_DIR / name)
    text = render_json(
        entries, detect_failures(entries), summarize(entries), name, **kwargs
    )
    return json.loads(text), text


def test_output_is_valid_json_with_the_documented_keys():
    data, text = _sample("dmesg_sample.log", generated_at=FIXED_TIME)

    assert text.endswith("\n")
    assert set(data) == {
        "source", "generated_at", "redacted", "total_entries", "time_span",
        "severity_counts", "sources", "findings", "top_problems", "first_errors",
    }
    assert data["source"] == "dmesg_sample.log"
    assert data["generated_at"] == "2026-12-10T07:30:15"
    assert data["redacted"] is True
    assert data["total_entries"] == 12
    assert data["time_span"] == {"first": "3.512345", "last": "25.000001"}
    assert data["severity_counts"] == {"ERROR": 3, "WARNING": 2, "INFO": 7}
    assert data["sources"]["Bluetooth"] == 11


def test_findings_contain_rule_count_advice_and_first_entry():
    data, _ = _sample("dmesg_sample.log")

    first = data["findings"][0]
    assert first["rule"] == "hci_command_timeout"
    assert first["title"] == "HCI command timeout"
    assert first["count"] == 1
    assert first["advice"]
    assert first["first_seen"] == {
        "timestamp": "12.883301",
        "source": "Bluetooth",
        "message": "hci0: command 0x0c03 tx timeout",
    }
    assert [f["rule"] for f in data["findings"]][-1] == "controller_reset"
    assert data["findings"][-1]["count"] == 2


def test_top_problems_and_first_errors():
    data, _ = _sample("dmesg_sample.log")

    # Equally frequent problems are listed alphabetically, so look it up
    # by message instead of relying on its position.
    assert {
        "message": "hci0: command <HEX> tx timeout",
        "severity": "ERROR",
        "count": 1,
    } in data["top_problems"]
    counts = [p["count"] for p in data["top_problems"]]
    assert counts == sorted(counts, reverse=True)
    assert len(data["first_errors"]) == 3
    assert data["first_errors"][0]["timestamp"] == "4.220114"


def test_max_errors_limits_first_errors():
    assert len(_sample("dmesg_sample.log", max_errors=1)[0]["first_errors"]) == 1
    assert _sample("dmesg_sample.log", max_errors=0)[0]["first_errors"] == []


def test_generated_at_is_null_without_a_time():
    assert _sample("dmesg_sample.log")[0]["generated_at"] is None


def test_mac_addresses_are_masked_everywhere_by_default():
    data, text = _sample("journal_sample.log")

    assert "AA:BB:CC:DD:EE:FF" not in text
    assert "<MAC>" in text
    assert data["redacted"] is True


def test_redaction_can_be_turned_off():
    data, text = _sample("journal_sample.log", redact=False)

    assert "AA:BB:CC:DD:EE:FF" in text
    assert data["redacted"] is False


def test_mac_in_source_name_is_masked():
    entries = [parse_line("[ 1.0] Bluetooth: hello")]
    text = render_json(
        entries, [], summarize(entries), "log AA:BB:CC:DD:EE:FF.txt"
    )

    assert "AA:BB:CC:DD:EE:FF" not in text


def test_healthy_empty_log():
    text = render_json([], [], summarize([]), "empty.log")
    data = json.loads(text)

    assert data["total_entries"] == 0
    assert data["findings"] == []
    assert data["top_problems"] == []
    assert data["first_errors"] == []
    assert data["time_span"] == {"first": None, "last": None}


def test_non_ascii_text_is_kept_readable():
    entries = [parse_line("[ 1.0] Bluetooth: error café")]
    text = render_json(entries, [], summarize(entries), "x.log")

    assert "café" in text


# --- command line ----------------------------------------------------------

def test_cli_format_json_prints_only_json(capsys):
    code = main([str(SAMPLE_DIR / "dmesg_sample.log"), "--format", "json"])
    out = capsys.readouterr().out

    assert code == EXIT_OK
    assert json.loads(out)["total_entries"] == 12


def test_cli_format_json_to_file(tmp_path, capsys):
    target = tmp_path / "r.json"

    code = main([str(SAMPLE_DIR / "journal_sample.log"), "--format", "json", "-o", str(target)])

    assert code == EXIT_OK
    assert json.loads(target.read_text(encoding="utf-8"))["total_entries"] == 11
    capsys.readouterr()


def test_cli_default_format_is_still_markdown(capsys):
    main([str(SAMPLE_DIR / "dmesg_sample.log")])

    assert capsys.readouterr().out.startswith("# Bluetooth Log Analysis Report")


def test_cli_rejects_unknown_format(capsys):
    try:
        main([str(SAMPLE_DIR / "dmesg_sample.log"), "--format", "xml"])
    except SystemExit as exit_info:
        assert exit_info.code == 2
    else:
        raise AssertionError("expected SystemExit")
    assert "--format" in capsys.readouterr().err


def test_cli_json_with_fail_on_findings_keeps_exit_code(capsys):
    code = main([str(SAMPLE_DIR / "dmesg_sample.log"), "--format", "json", "--fail-on-findings"])

    assert code == EXIT_FINDINGS
    json.loads(capsys.readouterr().out)  # still valid JSON


def test_json_can_be_piped_to_another_program():
    completed = subprocess.run(
        [sys.executable, "-m", "src", str(SAMPLE_DIR / "dmesg_sample.log"), "--format", "json"],
        cwd=ROOT, capture_output=True, text=True,
    )

    assert completed.returncode == 0
    assert json.loads(completed.stdout)["findings"]
    assert completed.stderr == ""
