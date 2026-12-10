# Bluetooth Log Analyzer

A Python tool that reads Linux Bluetooth logs (`dmesg`, `journalctl`, syslog),
classifies each entry as ERROR, WARNING or INFO, and will eventually detect
Bluetooth failure patterns and generate a readable analysis report.

Built as a learning project: Python, Linux, Git and network automation.

## Status

Work in progress. Implemented so far:

- [x] Log line parser (`src/parser.py`) for `dmesg` and `journalctl` formats
- [x] Keyword-based severity classification
- [x] Safe log file reader (`src/reader.py`)
- [x] Bluetooth failure detectors (`src/detectors.py`)
- [x] Summary statistics and MAC redaction (`src/stats.py`, `src/privacy.py`)
- [x] Report generator (`src/report.py`)
- [x] Command-line interface (`python -m src.analyzer`)
- [ ] Intelligent classification / AI-assisted troubleshooting

## Project structure

```
bluetooth-log-analyzer/
├── src/
│   ├── analyzer.py     # will coordinate the pipeline (not implemented yet)
│   ├── detectors.py    # known Bluetooth failure rules -> findings
│   ├── parser.py       # raw log line -> structured LogEntry
│   ├── privacy.py      # masks MAC addresses
│   ├── reader.py       # log file on disk -> list of LogEntry, with safe errors
│   └── stats.py        # counts by severity/source, repeated problems
├── tests/
│   ├── test_detectors.py # pytest tests for the failure rules
│   ├── test_parser.py  # pytest tests for the parser
│   └── test_reader.py  # pytest tests for the file reader
├── sample_logs/        # synthetic, sanitized example logs
└── reports/            # generated reports (git-ignored)
```

## Setup (Fedora / Linux)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install pytest
```

## Run the tests

From the project root, with the virtual environment active:

```bash
python -m pytest -v
```

## Quick usage

```python
from src.reader import LogReadError, read_log_file

try:
    entries = read_log_file("sample_logs/dmesg_sample.log")
except LogReadError as error:
    print(f"Could not read log: {error}")
else:
    for entry in entries:
        print(entry.severity.value, entry.source, entry.message)
```

`read_log_file` raises one exception type, `LogReadError`, for a missing file,
a directory, a permission problem or an invalid path. Corrupted bytes are
replaced rather than stopping the analysis.

## Supported log formats

| Format | Example |
|--------|---------|
| `dmesg` (default) | `[   12.883301] Bluetooth: hci0: command 0x0c03 tx timeout` |
| `dmesg -T` | `[Tue Dec  9 06:40:01 2026] Bluetooth: Core ver 2.22` |
| `journalctl` (short) | `Dec 09 06:42:10 fedora bluetoothd[1234]: Failed to set mode` |
| `journalctl -o short-iso` | `2026-12-09T06:42:10+0530 fedora bluetoothd[1234]: ...` |

## Privacy note

Real Bluetooth logs contain device MAC addresses. The files in `sample_logs/`
are synthetic. Save your own logs as `sample_logs/<name>.private.log` so they
are never committed.
