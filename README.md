# Bluetooth Log Analyzer

A Python command-line tool that reads Linux Bluetooth logs (`dmesg`,
`journalctl`, syslog, `bluetoothd`), classifies every entry as ERROR, WARNING
or INFO, detects known Bluetooth failure patterns, and writes a readable
Markdown report with a suggested first troubleshooting step for each failure.

It uses only the Python standard library. `pytest` is needed to run the tests.

Built as part of a learning roadmap towards AI and network automation
engineering: Python, Linux, Git, testing and automation.

## Features

- Parses `dmesg`, `dmesg -T`, `journalctl` (short and `short-iso`) and
  syslog-style lines; unrecognised lines are kept, never silently dropped.
- Keyword-based severity classification (ERROR / WARNING / INFO).
- Nine built-in failure rules: HCI command timeouts, failed opcodes, firmware
  load failures, refused connections, pairing problems, adapter mode failures,
  rfkill blocks, missing adapter, controller resets.
- Summary statistics: counts by severity and source, time span, most repeated
  problems (numbers and MAC addresses are normalised so repeats group).
- Markdown report; **MAC addresses are masked by default**.
- Reads a saved file, or collects live from `journalctl` / `dmesg`.
- Script-friendly: meaningful exit codes and `--fail-on-findings`.

## Setup (Fedora / Linux)

```bash
git clone https://github.com/aravindsai003/bluetooth-log-analyzer.git
cd bluetooth-log-analyzer
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
```

## Usage

Run from the project root.

```bash
# Analyze a saved log and print the report
python -m src.analyzer sample_logs/dmesg_sample.log

# Save the report to a file (folders are created if needed)
python -m src.analyzer sample_logs/journal_sample.log -o reports/journal.md

# Collect live from the Bluetooth service log (BlueZ daemon)
python -m src.analyzer --journal --since "1 hour ago"

# Collect live Bluetooth kernel messages (needs root if kernel.dmesg_restrict=1)
sudo .venv/bin/python -m src.analyzer --dmesg
```

`python -m src` is a shortcut for `python -m src.analyzer`.

### Options

| Option | Meaning |
|---|---|
| `LOG_FILE` / `--journal` / `--dmesg` | Choose exactly one source |
| `--unit NAME`, `--since TIME` | With `--journal`: systemd unit (default `bluetooth`) and start time |
| `-o`, `--output PATH` | Write the report to `PATH` instead of printing it |
| `--top N` | Repeated problems to list (default 5) |
| `--max-errors N` | First error entries to list (default 10) |
| `--no-redact` | Show MAC addresses (do not share such a report) |
| `--fail-on-findings` | Exit with status 1 if any known failure is detected |

### Exit codes

| Code | Meaning |
|---|---|
| 0 | Success |
| 1 | Failures detected (only with `--fail-on-findings`) |
| 2 | Bad arguments, log unreadable/uncollectable, or report not writable |

Errors are printed to standard error as `error: <message>`.

### Use as a library

```python
from src.analyzer import analyze_file
from src.reader import LogReadError

try:
    result = analyze_file("sample_logs/dmesg_sample.log")
except LogReadError as error:
    print(f"Could not read log: {error}")
else:
    for finding in result.findings:
        print(finding.rule.title, finding.count)
```

## Example output

```
### 1. HCI command timeout (1 occurrence)

- **Rule:** `hci_command_timeout`
- **First seen:** `[12.883301] Bluetooth: hci0: command 0x0c03 tx timeout`
- **Suggested first step:** The controller stopped answering HCI commands. ...
```

## Detected failures

| Rule | Detects |
|---|---|
| `hci_command_timeout` | `command 0x.... tx timeout` |
| `hci_opcode_failed` | `Opcode 0x.... failed` |
| `firmware_load_failure` | firmware could not be loaded |
| `connection_refused` | refused / failed connections |
| `pairing_problem` | pairing retries, timeouts, authentication failures |
| `set_mode_failed` | `Failed to set mode` |
| `rfkill_blocked` | adapter soft/hard blocked |
| `no_adapter` | no controller available |
| `controller_reset` | controller reset or hardware error |

To add a rule, append a `Rule` to `DEFAULT_RULES` in `src/detectors.py` and add
a test in `tests/test_detectors.py`.

## How it works

```
file / journalctl / dmesg
        |  reader.py / collector.py   (safe I/O, clear errors)
        v
   raw text lines
        |  parser.py                  (line -> LogEntry, severity)
        v
   list of LogEntry
        |-- detectors.py -> findings  (known failure patterns)
        |-- stats.py     -> summary   (counts, repeated problems)
        v
   report.py -> Markdown report       (privacy.py masks MAC addresses)
        ^
   analyzer.py coordinates the pipeline and provides the CLI
```

## Project structure

```
bluetooth-log-analyzer/
├── src/
│   ├── __main__.py     # python -m src
│   ├── analyzer.py     # pipeline + command-line interface
│   ├── collector.py    # live collection from journalctl / dmesg
│   ├── detectors.py    # failure rules -> findings
│   ├── parser.py       # raw line -> LogEntry (+ severity)
│   ├── privacy.py      # MAC address masking
│   ├── reader.py       # log file -> LogEntry list, safe errors
│   ├── report.py       # Markdown report rendering and saving
│   └── stats.py        # summary statistics
├── tests/              # one test module per source module
├── sample_logs/        # synthetic, sanitized example logs
├── reports/            # generated reports (git-ignored)
└── requirements-dev.txt
```

## Run the tests

```bash
python -m pytest -v
```

One test (unreadable file) is skipped when run as root, because root ignores
file permissions.

## Privacy

Real Bluetooth logs contain device MAC addresses. Save your own logs as
`sample_logs/<name>.private.log` so Git never commits them, and keep the
default MAC masking when sharing reports. The files in `sample_logs/` are
synthetic.

## Known limitations

- Severity comes from keywords in the message text, not from the structured
  priority that journald and the kernel record. A message like "0 errors" is
  flagged as ERROR, and a real problem without a keyword shows as INFO.
- Timestamps are kept as text exactly as logged; they are not converted to a
  common time zone, so entries from different sources are not merged by time.
- `dmesg` output is filtered by Bluetooth-related keywords, which can miss
  unusual driver names.

## Roadmap

- [x] Log line parser
- [x] Safe log file reader
- [x] Failure detectors
- [x] Summary statistics and MAC redaction
- [x] Markdown report generator
- [x] Command-line interface
- [x] Live collection (`journalctl`, `dmesg`)
- [ ] Use structured severity (journald priority, `dmesg --level`)
- [ ] JSON output for automation
- [ ] Continuous integration (run tests on every push)
- [ ] Intelligent log classification
- [ ] AI-assisted troubleshooting
