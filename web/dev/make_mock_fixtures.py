#!/usr/bin/env python3
"""Regenerate web/mock/ from the REAL backend's output. Never hand-edit fixtures.

For every input log this script starts the real backend (uvicorn
src.web.main:app, from the repository root), POSTs the log to /api/analyze and
saves exactly what the backend returned:

    mock/<name>.json         the analysis result (re-indented, otherwise unchanged)
    mock/<name>.report.md    the report body, verbatim
    mock/health.json         GET /api/health
    mock/index.json          which analysis id belongs to which fixture, plus the
                             Content-Disposition header of the report download

The only invented things are the input logs (the sample logs plus one synthetic
"large" log that exercises truncated entries, unrecognised lines, an over-long
line and invalid UTF-8). Analysis IDs and timestamps are whatever the backend
produced on this run.

Usage (from the repository root, or set BLA_REPO):
    pip install -r requirements.txt
    python3 web/dev/make_mock_fixtures.py
"""

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

WEB = Path(__file__).resolve().parents[1]
REPO = Path(os.environ.get("BLA_REPO", WEB.parent)).resolve()
OUT = WEB / "mock"
SAMPLES = REPO / "sample_logs"

# The "large" fixture is analysed by a second backend instance with a small
# entries cap, so the committed fixture stays small while still being a real
# truncated result (entries_truncated=true). Health for mock mode comes from
# the default instance.
LARGE_ENTRIES_CAP = 60


def synthetic_large_log() -> bytes:
    """150 journalctl short-iso lines plus the odd lines that raise warnings."""
    lines = []
    for i in range(150):
        minute, second = divmod(i * 7, 60)
        stamp = f"2026-12-09T06:{minute % 60:02d}:{second:02d}+0530"
        if i % 25 == 5:
            msg = f"connect error: Connection refused (111) to device AA:BB:CC:DD:EE:{i % 100:02d}"
        elif i % 25 == 11:
            msg = "Retrying pairing with 11:22:33:44:55:66"
        elif i % 40 == 20:
            msg = "Failed to set mode: Failed (0x03)"
        else:
            msg = f"Device event {i} handled"
        lines.append(f"{stamp} fedora bluetoothd[1234]: {msg}")
    lines.insert(40, "this line is not in any known log format")
    lines.insert(90, "neither is this one")
    lines.insert(120, "2026-12-09T07:10:00+0530 fedora bluetoothd[1234]: " + "x" * 5000)
    body = ("\n".join(lines) + "\n").encode("utf-8")
    # one invalid UTF-8 byte in an otherwise normal line
    return body.replace(b"Device event 77 handled", b"Device event \xff77 handled")


def start_backend(port: int, extra_env: dict):
    env = dict(os.environ, **extra_env)
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "src.web.main:app", "--port", str(port), "--log-level", "warning"],
        cwd=str(REPO), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            urllib.request.urlopen(f"{base}/api/health", timeout=1).read()
            return proc, base
        except Exception:
            time.sleep(0.1)
    proc.terminate()
    raise SystemExit(f"backend did not start on port {port}")


def post_file(base: str, filename: str, data: bytes) -> dict:
    boundary = uuid.uuid4().hex
    body = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        "Content-Type: application/octet-stream\r\n\r\n"
    ).encode() + data + f"\r\n--{boundary}--\r\n".encode()
    request = urllib.request.Request(
        f"{base}/api/analyze", data=body, method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        assert response.status == 201, response.status
        return json.loads(response.read())


def get_report(base: str, path: str):
    with urllib.request.urlopen(f"{base}{path}", timeout=30) as response:
        return response.read().decode("utf-8"), response.headers.get("Content-Disposition")


def main():
    OUT.mkdir(exist_ok=True)
    for old in OUT.iterdir():
        old.unlink()

    jobs = [  # (fixture name, upload file name, bytes, which backend)
        ("mock-dmesg", "dmesg_sample.log", (SAMPLES / "dmesg_sample.log").read_bytes(), "default"),
        ("mock-journal", "journal_sample.log", (SAMPLES / "journal_sample.log").read_bytes(), "default"),
        ("mock-journal-json", "journal_json_sample.log", (SAMPLES / "journal_json_sample.log").read_bytes(), "default"),
        ("mock-large", "large_sample.log", synthetic_large_log(), "small-cap"),
    ]

    procs = []
    try:
        default, base_default = start_backend(8011, {})
        procs.append(default)
        small, base_small = start_backend(8012, {"BTLA_MAX_RESULT_ENTRIES": str(LARGE_ENTRIES_CAP)})
        procs.append(small)

        with urllib.request.urlopen(f"{base_default}/api/health") as response:
            health = json.loads(response.read())
        index = {
            "note": "Generated by web/dev/make_mock_fixtures.py from real backend output. Do not edit.",
            "health": "health.json",
            "fixtures": {},
        }
        (OUT / "health.json").write_text(json.dumps(health, indent=2) + "\n")

        for name, upload_name, data, which in jobs:
            base = base_small if which == "small-cap" else base_default
            result = post_file(base, upload_name, data)
            report_text, disposition = get_report(base, result["report"]["url"])
            (OUT / f"{name}.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            (OUT / f"{name}.report.md").write_text(report_text, encoding="utf-8")
            index["fixtures"][name] = {
                "analysis_id": result["analysis_id"],
                "upload_name": upload_name,
                "report_file": f"{name}.report.md",
                "content_disposition": disposition,
            }
            print(f"{name}: {result['total_entries']} entries, truncated={result['entries_truncated']}, "
                  f"warnings={[w['code'] for w in result['warnings']]}")
        (OUT / "index.json").write_text(json.dumps(index, indent=2) + "\n")
    finally:
        for proc in procs:
            proc.terminate()
        for proc in procs:
            proc.wait(timeout=10)


if __name__ == "__main__":
    main()
