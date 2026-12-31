"""Tests of the build comparison: the engine (src/compare.py), the API and the command line.

The engine tests run real logs through the real analysis; only a few edge cases use hand-built
result dictionaries, which keeps them small and exact.
"""

import copy
import dataclasses
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from src import compare_cli
from src.compare import (
    comparison_filename, compare_results, render_markdown, sanitize_label,
)
from src.config import Settings
from src.service import analyze_upload

SAMPLES = Path(__file__).resolve().parent.parent / "sample_logs"
NOW = datetime(2026, 12, 21, 10, 0, 0, tzinfo=timezone.utc)
TIMEOUT = "[    1.000000] Bluetooth: hci0: command 0x0c03 tx timeout\n"
FIRMWARE = "[    2.000000] Bluetooth: hci0: Direct firmware load for intel/x.sfi failed with error -2\n"
PAIRING = "[    3.000000] bluetoothd[1]: Pairing failed with device AA:BB:CC:11:22:33\n"
RESET = "[    4.000000] Bluetooth: hci0: Controller reset complete\n"
INFO = "[    5.000000] Bluetooth: Core ver 2.22\n"
UNMATCHED = "[    6.000000] Bluetooth: hci0: unable to read supported features, error -5\n"


def analyse(text, settings=None, redact=True, name="x.log"):
    return analyze_upload(text.encode(), name, settings or Settings(), redact=redact).result


def sample(name):
    return analyze_upload((SAMPLES / name).read_bytes(), name, Settings()).result


def compare(old, new, **kwargs):
    return compare_results(analyse(old), analyse(new), now=NOW, **kwargs)


def by_rule(comparison):
    return {p["rule"]: p for p in comparison["problems"]}


# --- statuses, trends, counts ------------------------------------------------------------------


def test_new_fixed_and_still_present_are_told_apart():
    c = compare(TIMEOUT + FIRMWARE + INFO, TIMEOUT + PAIRING + INFO)
    rules = by_rule(c)
    assert rules["pairing_problem"]["status"] == "new"
    assert rules["pairing_problem"]["baseline"] is None
    assert rules["firmware_load_failure"]["status"] == "fixed"
    assert rules["firmware_load_failure"]["candidate"] is None
    assert rules["hci_command_timeout"]["status"] == "still_present"
    assert rules["hci_command_timeout"]["trend"] == "same"
    assert c["summary"] == {"new": 1, "fixed": 1, "still_present": 1, "worse": 0, "better": 0, "same": 1}


def test_trend_and_delta_for_a_problem_in_both_builds():
    worse = by_rule(compare(TIMEOUT, TIMEOUT * 4))["hci_command_timeout"]
    assert (worse["trend"], worse["delta"]) == ("worse", 3)
    better = by_rule(compare(TIMEOUT * 4, TIMEOUT))["hci_command_timeout"]
    assert (better["trend"], better["delta"]) == ("better", -3)


def test_new_and_fixed_have_a_null_trend_and_a_signed_delta():
    c = compare(FIRMWARE, PAIRING * 2)
    assert by_rule(c)["pairing_problem"]["trend"] is None
    assert by_rule(c)["pairing_problem"]["delta"] == 2
    assert by_rule(c)["firmware_load_failure"]["delta"] == -1


def test_rate_per_1000_entries_allows_for_log_length():
    c = compare(TIMEOUT * 2 + INFO * 8, TIMEOUT * 2 + INFO * 98)
    problem = by_rule(c)["hci_command_timeout"]
    assert problem["baseline"]["per_1000"] == 200.0
    assert problem["candidate"]["per_1000"] == 20.0
    assert problem["trend"] == "same"  # raw counts are equal


def test_example_lines_are_carried_and_masked():
    c = compare(INFO, PAIRING)
    seen = by_rule(c)["pairing_problem"]["candidate"]["first_seen"]
    assert "AA:BB:CC:11:22:33" not in json.dumps(c)
    assert "Pairing failed" in seen["message"]


def test_two_empty_logs_compare_without_errors():
    c = compare_results(analyse(INFO), analyse(INFO), now=NOW)
    assert c["problems"] == [] and c["categories"] == []
    assert c["verdict"] == {"status": "pass", "outcome": "unchanged", "reasons": []}
    assert c["log_size"]["ratio"] == 1.0


def test_zero_entries_give_null_rates_and_ratio():
    empty = {"findings": [], "total_entries": 0, "severity_counts": {}}
    c = compare_results(empty, empty, now=NOW)
    assert c["log_size"] == {
        "baseline_entries": 0, "candidate_entries": 0, "ratio": None, "comparable": False,
    }


# --- ordering, verdict, outcome ----------------------------------------------------------------


def test_regressions_are_listed_first():
    c = compare(TIMEOUT + FIRMWARE + RESET, TIMEOUT * 3 + PAIRING + RESET)
    order = [(p["status"], p["trend"]) for p in c["problems"]]
    assert order[0][0] == "new" and order[-1][0] == "fixed"
    assert order.index(("still_present", "worse")) < order.index(("still_present", "same"))


def test_new_error_level_problem_fails():
    c = compare(INFO, FIRMWARE)
    assert c["verdict"]["status"] == "fail"
    assert "Firmware load failure" in c["verdict"]["reasons"][0]
    assert c["verdict"]["outcome"] == "regressed"


def test_worse_error_level_problem_fails_with_both_counts():
    c = compare(TIMEOUT, TIMEOUT * 3)
    assert c["verdict"]["status"] == "fail"
    assert "from 1x to 3x" in c["verdict"]["reasons"][0]


def test_a_new_warning_alone_does_not_fail():
    c = compare(INFO, PAIRING)
    assert by_rule(c)["pairing_problem"]["severity"] == "WARNING"
    assert c["verdict"] == {"status": "pass", "outcome": "regressed", "reasons": []}


def test_improvement_and_mixed_outcomes():
    assert compare(TIMEOUT * 3, TIMEOUT)["verdict"]["outcome"] == "improved"
    assert compare(FIRMWARE, TIMEOUT)["verdict"]["outcome"] == "mixed"
    assert compare(TIMEOUT, TIMEOUT)["verdict"]["outcome"] == "unchanged"


def test_swapping_the_logs_swaps_the_statuses():
    old, new = TIMEOUT + FIRMWARE, TIMEOUT * 3 + PAIRING
    forward, backward = compare(old, new), compare(new, old)
    for rule, problem in by_rule(forward).items():
        other = by_rule(backward)[rule]
        assert other["status"] == {
            "new": "fixed", "fixed": "new", "still_present": "still_present"}[problem["status"]]
        assert other["delta"] == -problem["delta"]
        if problem["trend"] in ("worse", "better"):
            assert other["trend"] == {"worse": "better", "better": "worse"}[problem["trend"]]


# --- the sample logs (synthetic, in sample_logs/) ----------------------------------------------


def test_sample_logs_give_the_documented_comparison():
    c = compare_results(sample("compare_baseline.log"), sample("compare_candidate.log"), now=NOW)
    rules = by_rule(c)
    assert {r: (p["status"], p["trend"]) for r, p in rules.items()} == {
        "connection_refused": ("new", None),
        "pairing_problem": ("new", None),
        "hci_command_timeout": ("still_present", "worse"),
        "controller_reset": ("still_present", "same"),
        "hci_opcode_failed": ("still_present", "better"),
        "firmware_load_failure": ("fixed", None),
        "acl_unknown_handle": ("fixed", None),
    }
    assert c["verdict"]["status"] == "fail" and c["verdict"]["outcome"] == "mixed"
    assert c["unmatched_errors"] == {"baseline": 0, "candidate": 1}
    assert [w["code"] for w in c["warnings"]] == ["more_unmatched_errors"]
    assert (c["baseline"]["kernel_version"], c["candidate"]["kernel_version"]) == (
        "6.11.4-300.fc41.x86_64", "6.12.1-200.fc41.x86_64")


# --- areas, severity table, sizes, warnings ----------------------------------------------------


def test_areas_summarise_by_category():
    c = compare(TIMEOUT + FIRMWARE, TIMEOUT * 2 + PAIRING)
    areas = {a["category"]: a for a in c["categories"]}
    assert areas["pairing"]["new"] == 1 and areas["pairing"]["outcome"] == "regressed"
    assert areas["firmware"]["fixed"] == 1 and areas["firmware"]["outcome"] == "improved"
    assert areas["hci"]["still_present"] == 1
    assert (areas["hci"]["baseline_count"], areas["hci"]["candidate_count"]) == (1, 2)
    assert c["categories"][0]["outcome"] == "regressed"


def test_severity_table_has_deltas():
    c = compare(TIMEOUT, TIMEOUT * 3 + PAIRING)
    # The plain dmesg format has no priority, so a line saying "failed" counts as an error line.
    assert c["severity_counts"]["ERROR"] == {"baseline": 1, "candidate": 4, "delta": 3}
    assert c["severity_counts"]["WARNING"] == {"baseline": 0, "candidate": 0, "delta": 0}


def test_identical_logs_warn():
    c = compare(TIMEOUT + INFO, TIMEOUT + INFO)
    assert [w["code"] for w in c["warnings"]] == ["identical_logs", "kernel_version_unknown"]


def test_different_sizes_warn_and_are_not_comparable():
    c = compare(TIMEOUT + INFO * 4, TIMEOUT + INFO * 40)
    assert "different_log_sizes" in [w["code"] for w in c["warnings"]]
    assert c["log_size"]["comparable"] is False
    assert compare(TIMEOUT + INFO * 4, TIMEOUT + INFO * 5)["log_size"]["comparable"] is True


def test_unmatched_errors_are_counted_and_warn_when_they_grow():
    c = compare(TIMEOUT, TIMEOUT + UNMATCHED * 2)
    assert c["unmatched_errors"] == {"baseline": 0, "candidate": 2}
    assert "more_unmatched_errors" in [w["code"] for w in c["warnings"]]


def test_unmatched_errors_are_unknown_when_entries_were_cut():
    small = dataclasses.replace(Settings(), max_result_entries=1)
    cut = analyze_upload((TIMEOUT * 3).encode(), "x.log", small).result
    assert cut["entries_truncated"] is True
    c = compare_results(cut, analyse(TIMEOUT), now=NOW)
    assert c["unmatched_errors"] == {"baseline": None, "candidate": 0}
    assert "more_unmatched_errors" not in [w["code"] for w in c["warnings"]]


def test_swapped_iso_logs_warn_that_the_candidate_is_older():
    def journal(day):
        return f"Dec {day:02d} 10:00:00 host kernel: Bluetooth: hci0: command 0x0c03 tx timeout\n"
    new = {"time_span": {"first": "2025-12-10T01:20:00+0000", "last": "2025-12-10T01:30:00+0000"}}
    old = {"time_span": {"first": "2025-12-11T01:20:00+0000", "last": "2025-12-11T01:30:00+0000"}}
    c = compare_results({**analyse(TIMEOUT), **old}, {**analyse(TIMEOUT), **new}, now=NOW)
    assert "candidate_looks_older" in [w["code"] for w in c["warnings"]]
    c = compare_results({**analyse(TIMEOUT), **new}, {**analyse(TIMEOUT), **old}, now=NOW)
    assert "candidate_looks_older" not in [w["code"] for w in c["warnings"]]
    assert journal(1)  # the helper documents the real format; the spans above are what it yields


def _with_entries(result, stamps, span=None):
    entries = [{"severity": "INFO", "source": None, "message": "m", "timestamp": s, "rules": []}
               for s in stamps]
    out = {**result, "entries": entries, "entries_truncated": False}
    if span:
        out["time_span"] = {"first": span[0], "last": span[1]}
    return out


def test_time_zone_free_timestamps_never_trigger_the_order_warning():
    """Two machines' wall clocks cannot be ordered, so only zone-aware times are compared."""
    new = {**analyse(TIMEOUT), "time_span": {"first": "2025-12-10T01:20:00", "last": "2025-12-10T01:30:00"}}
    old = {**analyse(TIMEOUT), "time_span": {"first": "2025-12-11T01:20:00", "last": "2025-12-11T01:30:00"}}
    c = compare_results(old, new, now=NOW)
    assert "candidate_looks_older" not in [w["code"] for w in c["warnings"]]


def test_an_out_of_order_log_does_not_cause_a_false_order_warning():
    """time_span is first/last as read; the earliest and latest entry are what count."""
    base = _with_entries(analyse(TIMEOUT),
                         ["2025-12-11T10:00:00+0000", "2025-12-11T08:00:00+0000"],
                         span=("2025-12-11T10:00:00+0000", "2025-12-11T08:00:00+0000"))
    cand = _with_entries(analyse(TIMEOUT), ["2025-12-11T09:00:00+0000", "2025-12-11T09:30:00+0000"])
    assert "candidate_looks_older" not in [w["code"] for w in compare_results(base, cand, now=NOW)["warnings"]]
    swapped = compare_results(cand, _with_entries(analyse(TIMEOUT), ["2025-12-11T07:00:00+0000"]), now=NOW)
    assert "candidate_looks_older" in [w["code"] for w in swapped["warnings"]]


def test_different_lines_with_the_same_totals_are_not_called_identical():
    a = "[    1.000000] Bluetooth: Core ver 2.22\n"
    b = "[    1.000000] Bluetooth: Core ver 2.23\n"
    assert "identical_logs" not in [w["code"] for w in compare(a, b)["warnings"]]
    assert "identical_logs" in [w["code"] for w in compare(a, a)["warnings"]]


def test_uptime_time_spans_never_trigger_the_order_warning():
    c = compare(TIMEOUT, TIMEOUT * 2)
    assert "candidate_looks_older" not in [w["code"] for w in c["warnings"]]


def test_redaction_difference_warns():
    c = compare_results(analyse(TIMEOUT), analyse(TIMEOUT, redact=False), now=NOW)
    assert "redaction_differs" in [w["code"] for w in c["warnings"]]


# --- inputs, labels, filename ------------------------------------------------------------------


def test_inputs_are_not_changed():
    a, b = analyse(TIMEOUT + FIRMWARE), analyse(TIMEOUT * 2 + PAIRING)
    before = copy.deepcopy((a, b))
    compare_results(a, b, "one", "two", now=NOW)
    assert (a, b) == before


def test_labels_default_and_are_sanitised():
    c = compare(TIMEOUT, TIMEOUT)
    assert (c["baseline"]["label"], c["candidate"]["label"]) == ("Baseline (N-1)", "Candidate (N)")
    assert sanitize_label("  build\t 41\n", "d") == "build 41"
    assert sanitize_label("", "d") == "d" and sanitize_label(None, "d") == "d"
    assert sanitize_label("\u202egnp.exe\x00\x07", "d") == "gnp.exe"
    assert "AA:BB:CC:11:22:33" not in sanitize_label("dev AA:BB:CC:11:22:33", "d")
    assert len(sanitize_label("x" * 500, "d")) == 60


def test_comparison_filename():
    assert comparison_filename("a" * 32, "b" * 32) == "bluetooth-compare-aaaaaaaa-bbbbbbbb.md"


def test_the_result_is_json_serialisable_and_versioned():
    c = compare(TIMEOUT, PAIRING)
    assert json.loads(json.dumps(c)) == c
    assert c["schema_version"] == "1.0" and c["generated_at"] == "2026-12-21T10:00:00Z"


# --- Markdown report ---------------------------------------------------------------------------


def test_markdown_report_structure():
    md = render_markdown(compare_results(
        sample("compare_baseline.log"), sample("compare_candidate.log"), now=NOW))
    for heading in ("# Bluetooth regression comparison", "## Verdict: FAIL (mixed)", "## Summary",
                    "## Problems", "## Areas", "## Error lines no rule matched", "## Notes", "## Limits"):
        assert heading in md
    assert "| NEW | Connection refused or failed | ERROR |" in md
    assert "from 2x to 5x" in md and "->" not in md
    assert "AA:BB:CC:11:22:33" not in md


def test_markdown_cannot_be_broken_by_labels_or_messages():
    hostile = "x | `y` <script>alert(1)</script> *z* _w_\n# heading"
    c = compare_results(analyse(TIMEOUT), analyse(TIMEOUT * 2), hostile, hostile, now=NOW)
    md = render_markdown(c)
    for line in md.splitlines():  # markup only ever appears inside a code span
        if "<script>" in line:
            assert line[: line.index("<script>")].count("`") % 2 == 1
    assert all(line.count("|") >= 3 or not line.startswith("|") for line in md.splitlines())
    assert "\n# heading" not in md


def test_markdown_escapes_titles_and_advice_from_a_custom_rules_file():
    """Rule text comes from a rules file the operator controls; it must not break the tables."""
    finding = {
        "rule": "custom", "title": "Odd | <b>title</b> *x*", "category": "a|b", "severity": "ERROR",
        "advice": "Try | this <i>first</i>", "count": 2,
        "first_seen": {"timestamp": "1", "source": None, "message": "line | with `tick`"},
        "last_seen": {"timestamp": "2", "source": None, "message": "line"},
    }
    plain = {"findings": [], "total_entries": 5, "severity_counts": {"ERROR": 0}}
    bad = {"findings": [finding], "total_entries": 5, "severity_counts": {"ERROR": 2}}
    md = render_markdown(compare_results(plain, bad, now=NOW))

    assert "<b>" not in md and "<i>" not in md
    assert "Odd \\| &lt;b&gt;title&lt;/b&gt; \\*x\\*" in md
    row = next(line for line in md.splitlines() if line.startswith("| NEW |"))
    assert row.replace("\\|", "").count("|") == 7  # six cells, no stray separators


def test_markdown_rule_text_cannot_become_a_link_or_image():
    finding = {
        "rule": "custom", "title": "[click](http://evil.example) ![x](http://evil.example/p.png)",
        "category": "x", "severity": "ERROR", "advice": "[more](http://evil.example)", "count": 1,
        "first_seen": None, "last_seen": None,
    }
    plain = {"findings": [], "total_entries": 1, "severity_counts": {}}
    bad = {"findings": [finding], "total_entries": 1, "severity_counts": {"ERROR": 1}}
    md = render_markdown(compare_results(plain, bad, now=NOW))
    assert "[click]" not in md.replace("\\[click\\]", "") and "![" not in md.replace("!\\[", "")


def test_a_custom_info_rule_is_listed_and_never_fails():
    finding = {
        "rule": "custom_info", "title": "Just so you know", "category": "misc", "severity": "INFO",
        "advice": "", "count": 3, "first_seen": None, "last_seen": None,
    }
    plain = {"findings": [], "total_entries": 4, "severity_counts": {}}
    noted = {"findings": [finding], "total_entries": 4, "severity_counts": {}}
    c = compare_results(plain, noted, now=NOW)
    assert by_rule(c)["custom_info"]["severity"] == "INFO"
    assert c["verdict"]["status"] == "pass"
    assert "Just so you know" in render_markdown(c)


def test_markdown_without_problems_says_so():
    md = render_markdown(compare_results(analyse(INFO), analyse(INFO), now=NOW))
    assert "Neither log contains a problem" in md and "No area has a known problem." in md


# --- command line ------------------------------------------------------------------------------


def run_cli(*args):
    return compare_cli.main([str(a) for a in args])


def test_cli_text_and_exit_codes(capsys):
    old, new = SAMPLES / "compare_baseline.log", SAMPLES / "compare_candidate.log"
    assert run_cli(old, new) == 0
    assert "Verdict: FAIL (mixed)" in capsys.readouterr().out
    assert run_cli(old, new, "--fail-on-regression") == 1
    assert run_cli(old, old, "--fail-on-regression") == 0


def test_cli_json_and_markdown_output_file(tmp_path, capsys):
    old, new = SAMPLES / "compare_baseline.log", SAMPLES / "compare_candidate.log"
    assert run_cli(old, new, "--format", "json") == 0
    assert json.loads(capsys.readouterr().out)["summary"]["new"] == 2
    target = tmp_path / "report.md"
    assert run_cli(old, new, "--format", "markdown", "-o", target,
                   "--baseline-label", "build 41", "--candidate-label", "build 42") == 0
    text = target.read_text(encoding="utf-8")
    assert "`build 41`" in text and "`build 42`" in text
    assert capsys.readouterr().out == ""


def test_cli_errors_have_no_traceback(tmp_path, capsys):
    good = SAMPLES / "compare_baseline.log"
    assert run_cli(tmp_path / "missing.log", good) == 2
    assert "error:" in capsys.readouterr().err
    empty = tmp_path / "empty.log"
    empty.write_bytes(b"")
    assert run_cli(good, empty) == 2
    assert "Traceback" not in capsys.readouterr().err
    assert run_cli(good, good, "-o", tmp_path / "no" / "dir" / "x.md") == 2
    assert "cannot write" in capsys.readouterr().err


def test_cli_never_overwrites_an_input_log(tmp_path, capsys):
    old = tmp_path / "old.log"
    new = tmp_path / "new.log"
    old.write_bytes((SAMPLES / "compare_baseline.log").read_bytes())
    new.write_bytes((SAMPLES / "compare_candidate.log").read_bytes())
    before = old.read_bytes()
    link = tmp_path / "report.md"
    link.symlink_to(old)
    for target in (old, new, tmp_path / "." / "old.log", link):
        assert run_cli(old, new, "-o", target) == 2
        assert "one of the input logs" in capsys.readouterr().err
    assert old.read_bytes() == before


def test_cli_refuses_an_oversized_input_after_reading_only_a_little(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("BTLA_MAX_UPLOAD_BYTES", "1024")
    big = tmp_path / "big.log"
    big.write_bytes(TIMEOUT.encode() * 1000)
    reads = []
    real = compare_cli._read_limited
    monkeypatch.setattr(compare_cli, "_read_limited",
                        lambda path, limit: reads.append(limit) or real(path, limit))
    assert run_cli(big, SAMPLES / "compare_baseline.log") == 2
    assert "error:" in capsys.readouterr().err
    assert reads == [1024]


def test_cli_keeps_the_old_report_when_writing_fails(tmp_path, monkeypatch, capsys):
    target = tmp_path / "report.md"
    target.write_text("previous report", encoding="utf-8")

    def broken(source, destination):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(compare_cli.os, "replace", broken)
    old, new = SAMPLES / "compare_baseline.log", SAMPLES / "compare_candidate.log"
    assert run_cli(old, new, "--format", "markdown", "-o", target) == 2
    assert target.read_text(encoding="utf-8") == "previous report"
    assert [f.name for f in tmp_path.iterdir()] == ["report.md"]  # no stray temporary file
    assert "cannot write" in capsys.readouterr().err


def test_read_limited_reads_one_byte_more_than_the_limit_and_no_more(tmp_path):
    path = tmp_path / "x.log"
    path.write_bytes(b"a" * 5000)
    assert len(compare_cli._read_limited(str(path), 100)) == 101
    assert len(compare_cli._read_limited(str(path), 10_000)) == 5000


# --- kernel version ----------------------------------------------------------------------------

def banner(version):
    return f"[    0.000000] Linux version {version} (mockbuild@host) (gcc 14.2.1) #1 SMP\n"


def warning_codes(comparison):
    return [w["code"] for w in comparison["warnings"]]


def test_each_side_shows_the_kernel_version_from_its_boot_banner():
    c = compare(banner("6.11.4-300.fc41.x86_64") + TIMEOUT, banner("6.12.1-200.fc41.x86_64") + TIMEOUT)

    assert c["baseline"]["kernel_version"] == "6.11.4-300.fc41.x86_64"
    assert c["candidate"]["kernel_version"] == "6.12.1-200.fc41.x86_64"
    assert not {"kernel_version_unknown", "same_kernel_version", "candidate_kernel_older"} & set(warning_codes(c))


def test_the_banner_is_found_in_journalctl_and_syslog_lines_too():
    journal = "Dec 29 10:00:01 fedora kernel: Linux version 6.12.1-200.fc41.x86_64 (mockbuild@host)\n"
    assert compare(journal + TIMEOUT, journal + TIMEOUT)["baseline"]["kernel_version"] == "6.12.1-200.fc41.x86_64"


def test_only_the_version_word_is_kept_never_the_build_host_or_user():
    c = compare(banner("6.11.4-300.fc41.x86_64") + TIMEOUT, TIMEOUT)

    assert "mockbuild" not in str(c) and "gcc" not in str(c)


def test_a_log_without_a_banner_has_no_kernel_version_and_says_so():
    c = compare(TIMEOUT, banner("6.12.1-200.fc41.x86_64") + TIMEOUT)

    assert c["baseline"]["kernel_version"] is None
    note = next(w for w in c["warnings"] if w["code"] == "kernel_version_unknown")
    assert "baseline log" in note["message"] and "journalctl -k -b" in note["message"]
    assert "both logs" in next(w for w in compare(TIMEOUT, TIMEOUT)["warnings"]
                               if w["code"] == "kernel_version_unknown")["message"]


def test_the_same_kernel_in_both_logs_is_pointed_out_without_calling_it_the_same_build():
    c = compare(banner("6.12.1-200.fc41.x86_64") + TIMEOUT, banner("6.12.1-200.fc41.x86_64") + TIMEOUT * 2)

    note = next(w for w in c["warnings"] if w["code"] == "same_kernel_version")
    assert "6.12.1-200.fc41.x86_64" in note["message"] and "may come from the same build" in note["message"]


def test_a_candidate_with_an_older_kernel_warns_about_a_swap():
    c = compare(banner("6.12.1-200.fc41.x86_64") + TIMEOUT, banner("6.11.4-300.fc41.x86_64") + TIMEOUT)

    assert "candidate_kernel_older" in warning_codes(c)


def test_kernel_numbers_are_compared_as_numbers_not_as_text():
    # As text "6.9.5" > "6.10.2"; as numbers 6.10.2 is newer.
    ok = compare(banner("6.9.5-100.fc40.x86_64") + TIMEOUT, banner("6.10.2-100.fc40.x86_64") + TIMEOUT)
    swapped = compare(banner("6.10.2-100.fc40.x86_64") + TIMEOUT, banner("6.9.5-100.fc40.x86_64") + TIMEOUT)

    assert "candidate_kernel_older" not in warning_codes(ok)
    assert "candidate_kernel_older" in warning_codes(swapped)


def test_a_different_build_of_an_equal_kernel_number_is_not_called_older():
    c = compare(banner("6.12.1-200.fc41.x86_64") + TIMEOUT, banner("6.12.1-100.fc41.x86_64") + TIMEOUT)

    assert not {"candidate_kernel_older", "same_kernel_version"} & set(warning_codes(c))


def test_kernel_warnings_never_change_the_verdict():
    clean = banner("6.12.1-200.fc41.x86_64") + INFO
    c = compare(clean, clean)

    assert c["verdict"]["status"] == "pass"


def test_an_analysis_without_the_field_or_with_a_strange_value_has_no_kernel_version():
    from src.compare import compare_results

    result = analyse(TIMEOUT)
    result.pop("kernel_version")
    odd = dict(analyse(TIMEOUT), kernel_version="6.1 <script>alert(1)</script>")

    c = compare_results(result, odd)

    assert c["baseline"]["kernel_version"] is None and c["candidate"]["kernel_version"] is None


def test_the_markdown_report_shows_both_kernel_versions():
    c = compare(banner("6.11.4-300.fc41.x86_64") + TIMEOUT, TIMEOUT)

    report = render_markdown(c)

    assert "| Kernel | `6.11.4-300.fc41.x86_64` | `not found` |" in report
