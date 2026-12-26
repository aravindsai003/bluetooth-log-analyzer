# Bluetooth Log Analyzer

[![tests](https://github.com/aravindsai003/bluetooth-log-analyzer/actions/workflows/tests.yml/badge.svg)](https://github.com/aravindsai003/bluetooth-log-analyzer/actions/workflows/tests.yml)

A Python tool that reads Linux Bluetooth logs (`dmesg`, `journalctl`, syslog,
`bluetoothd`), classifies every entry as ERROR, WARNING or INFO, detects known
Bluetooth failure patterns, and writes a readable Markdown report with a suggested
first troubleshooting step for each failure. Use it from the command line, or
upload logs in the browser through the bundled web app.

The analysis engine and the command line use only the Python standard library
(`pytest` is needed to run the tests). The web API and web app add FastAPI and
uvicorn; install them with `pip install -r requirements.txt`.

Built as part of a learning roadmap towards AI and network automation
engineering: Python, Linux, Git, testing and automation.

## Features

- Parses `dmesg` (plain, `-T`, `-x`, `-r`), `journalctl` (short, `short-iso`, `-o json`) and
  syslog-style lines; unrecognised lines are kept, never silently dropped.
- Severity (ERROR / WARNING / INFO) comes from the **real log priority** when the log has one
  (`journalctl -o json`, `dmesg -x`, `dmesg -r`), with a keyword fallback for plain text logs.
- 24 built-in failure rules, with wording checked against the Linux kernel and BlueZ
  source: HCI command and link timeouts, failed opcodes, firmware load failures and
  timeouts, refused connections and failed profile connections, pairing problems,
  adapter mode failures, rfkill blocks, missing adapter, controller resets and
  failed resets, USB transport errors, and more (table below).
- Summary statistics: counts by severity and source, time span, most repeated
  problems (numbers and MAC addresses are normalised so repeats group).
- Markdown report or JSON (`--format json`) for other programs;
  **MAC addresses are masked by default**.
- Reads a saved file, or collects live from `journalctl` / `dmesg`.
- Script-friendly: meaningful exit codes and `--fail-on-findings`.
- **Build comparison (regression check):** compare the log of an older build with a newer
  one and see which known problems are new, fixed or still present, and whether they got
  worse (command line and API; see [Comparing two builds](#comparing-two-builds)).
- Web app and HTTP API: upload a log in the browser, see findings, statistics and log
  entries, and download the report. One command runs it (`python -m src.web`).

## Where things live

The code is split into four layers. A layer only uses layers with a smaller number,
never a bigger one, so you can read the engine without knowing anything about the web:

| Layer | Files | What it does | Needs |
|---|---|---|---|
| 1. Engine | `parser`, `reader`, `collector`, `detectors`, `stats`, `privacy`, `report`, `analyzer`, `compare`, `compare_cli` (all in `src/`) | Turn log text into entries, findings, statistics and a report; compare two analyses; the command lines are `analyzer.py` and `compare_cli.py` | standard library |
| 2. Service | `config`, `service`, `contract`, `store`, `file_store`, `storage/` | Settings, "uploaded bytes in, result out", the API's constants, and where results are kept (memory, files or SQLite) | standard library |
| 2b. Accounts | `src/auth/`, `src/storage/sqlite_users.py` | Optional users, roles, password hashing, sessions, reset codes, usage counts (see [Accounts](#accounts-optional)) | standard library |
| 3. Web | `src/web/app.py`, `site.py`, `__main__.py`, plus `errors.py`, `limits.py`, `admission.py`, `guard.py`, `auth_gate.py`, `auth_routes.py`, `main.py` | HTTP endpoints, serving the pages, size limit, upload admission, Host/Origin checks, sign-in gate, error format | FastAPI, uvicorn |
| 4. Front end | `web/` | The pages in the browser (written by PLANY) | a browser |

Only `src/web/app.py`, `site.py` and `__main__.py` import a web framework directly.

### I want to change...

| ...this | Look in | Its tests |
|---|---|---|
| How a log line is read, or how severity is decided | `src/parser.py` | `test_parser.py`, `test_structured_severity.py` |
| A failure rule, or a new one | `src/detectors.py` (`DEFAULT_RULES`), or a JSON rules file via `BTLA_RULES_FILE` | `test_detectors.py`, `test_rules_config.py` |
| Counts, repeated problems, time span | `src/stats.py` | `test_stats.py` |
| MAC address masking | `src/privacy.py` | `test_stats.py` |
| Report wording or layout (Markdown, JSON) | `src/report.py` | `test_report.py`, `test_json_report.py` |
| Command-line options and exit codes | `src/analyzer.py` | `test_analyzer.py` |
| Live collection from `journalctl` / `dmesg` | `src/collector.py` | `test_collector.py` |
| Upload limits and other `BTLA_*` settings | `src/config.py` | `test_config.py` |
| What the API returns for an analysis | `src/service.py` | `test_service.py`, `test_contract.py` |
| Endpoints, status codes, error JSON | `src/web/app.py`, `src/web/errors.py` | `test_api.py` |
| Rejecting oversized uploads | `src/web/limits.py` (bytes), `src/service.py` (lines) | `test_web_limits.py`, `test_security.py` |
| How many uploads run at once | `src/web/admission.py`, `src/config.py` (`BTLA_MAX_CONCURRENT_UPLOADS`) | `test_security.py`, `test_api.py` |
| Which hosts and websites may call the API | `src/web/guard.py`, `src/config.py` (`BTLA_ALLOWED_HOSTS`, `BTLA_CORS_ORIGINS`) | `test_security.py`, `test_api.py` |
| Where results are stored | `src/store.py` (memory, store choice), `src/file_store.py` (files), `src/storage/` (SQLite repository, migrations, shared types) | `test_store.py`, `test_file_store.py`, `test_sqlite_repository.py`, `test_storage_base.py` |
| Storage accounting and the size report | `src/storage/accounting.py`, `src/storage/sqlite_accounting.py`, `src/storage/__main__.py` | `test_storage_accounting.py` |
| Accounts, sign-in, admin endpoints, per-user history | `src/auth/`, `src/storage/sqlite_users.py`, `src/web/auth_gate.py`, `src/web/auth_routes.py` | `test_auth_core.py`, `test_auth_api.py` |
| The history list and delete endpoints | `src/web/app.py`, `src/contract.py` (pagination, list body) | `test_api.py`, `test_contract.py` |
| Serving the pages, `python -m src.web` | `src/web/site.py`, `src/web/__main__.py` | `test_web_main.py`, `test_api.py` |
| What the pages look like | `web/` (see [web/README.md](web/README.md)) | `web/tests/` |

Two documents must follow your change. Only the first is checked by a test:
- A rule or API change must also appear in [docs/api-contract.md](docs/api-contract.md)
  (a test fails if it is out of date; get the current rules table with
  `python -c "from tests.contract_examples import rules_table; print(rules_table())"`).
- The rule table in this README (under "Detected failures") has no test, so update it by hand.

### One upload, step by step

1. The browser sends `POST /api/analyze`. `src/web/limits.py` refuses a body that is too big.
2. `src/web/app.py` reads the `file` and `redact` fields.
3. `src/service.py` decodes the bytes and splits them into lines, then runs the engine:
   `src/parser.py` makes entries, `src/detectors.py` and `src/stats.py` analyse them
   (coordinated by `src/analyzer.py`), and `src/report.py` writes the Markdown report.
4. The store (`src/storage/sqlite_repository.py`, `src/file_store.py` or the in-memory one in `src/store.py`) keeps the result under a random ID.
5. `src/web/app.py` returns the JSON; `GET /api/results/{id}` and `.../report` read it back.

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

# Machine-readable output for scripts
python -m src.analyzer sample_logs/dmesg_sample.log --format json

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
| `--format {markdown,json}` | Report format (default `markdown`) |
| `--top N` | Repeated problems to list (default 5) |
| `--max-errors N` | First error entries to list (default 10) |
| `--no-redact` | Show MAC addresses (do not share such a report) |
| `--fail-on-findings` | Exit with status 1 if any known failure is detected |
| `--rules FILE` | Use detection rules from a JSON file instead of the built-in rules |
| `--dump-rules` | Print the built-in rules as JSON (a starting point for `--rules`) and exit |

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

## Comparing two builds

Regression check for testers: give it the log of the older build (N-1) and of the newer
build (N). It runs the same analysis on both and tells you which known problems are
**new** in the newer build, which are **fixed**, and which are **still present**, and
for those whether they got **worse** or **better**.

```bash
python -m src.compare_cli old_build.log new_build.log                # readable summary
python -m src.compare_cli old.log new.log --format markdown -o compare.md
python -m src.compare_cli old.log new.log --fail-on-regression       # exit 1 on a regression
```

- **Verdict:** `fail` when an error-level problem is new or has more occurrences than before.
  A new warning alone does not fail. The verdict also says whether the build `regressed`,
  `improved`, is `mixed` or `unchanged`.
- **Fair numbers:** counts are matching log lines, so the result also gives the rate per 1,000
  lines and warns when the two logs differ a lot in length, look swapped or are identical.
- **Beyond the rules:** problems are matched by detection rule. Error lines that no rule
  recognises are counted too, and you are warned when the newer build has more of them.
- **In the web API:** upload both logs with `POST /api/analyze`, then
  `GET /api/compare?baseline=ID&candidate=ID` (JSON) or `GET /api/compare/report?...`
  (Markdown). Nothing extra is stored. See `docs/api-contract.md` section 3.8.
- `sample_logs/compare_baseline.log` and `compare_candidate.log` are **synthetic** examples
  (written for this feature from real kernel and BlueZ message formats, not captured from
  hardware) so you can try it straight away.

Limits: it compares by rule, so a failure that no rule knows shows up only as an increase in
"error lines no rule matched". Add rules (`--rules FILE`) as real logs reveal new failures.

## Supported log formats

| Source | Example | Severity from |
|---|---|---|
| `dmesg` | `[   12.883301] Bluetooth: hci0: ...` | keywords |
| `dmesg -T` | `[Tue Dec  9 06:40:01 2026] Bluetooth: ...` | keywords |
| `dmesg -x` | `kern  :err   : [   12.883301] Bluetooth: ...` | real level |
| `dmesg -r` | `<3>[   12.883301] Bluetooth: ...` | real level |
| `journalctl` (short) | `Dec 09 06:42:10 fedora bluetoothd[1234]: ...` | keywords |
| `journalctl -o short-iso` | `2026-12-09T06:42:10+0530 fedora bluetoothd[1234]: ...` | keywords |
| `journalctl -o json` | `{"PRIORITY":"3","MESSAGE":"..."}` | real priority |

Levels 0-3 (emerg, alert, crit, err) are ERROR, 4 (warn) is WARNING and 5-7
(notice, info, debug) are INFO. Live collection (`--journal`, `--dmesg`) uses
`journalctl -o json` and `dmesg --decode`, so it always carries the real level.
For the best results when saving logs yourself, use those same options.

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
| `hci_command_timeout` | `command 0x.... tx timeout` (also without the opcode) |
| `hci_opcode_failed` | `Opcode 0x.... failed` |
| `firmware_load_failure` | firmware could not be loaded, or timed out (`Firmware loading timeout`, `Device boot timeout`, `FW Download Timeout`), a corrupted or wrong-size patch file, a missing Qualcomm rampatch or NVM file, a truncated MediaTek firmware image |
| `connection_refused` | refused / failed connections |
| `pairing_problem` | pairing retries, timeouts, authentication failures, timeouts and rejections (BlueZ `Authentication Failed` / `Timeout` / `Rejected`), and LE pairing (SMP) errors such as `failed to fall back to legacy SMP` |
| `set_mode_failed` | `Failed to set mode` |
| `rfkill_blocked` | adapter soft/hard blocked |
| `no_adapter` | no controller available |
| `controller_reset` | controller reset or hardware error (warning) |
| `controller_not_accepting_commands` | `Controller not accepting commands anymore: ncmd = 0` |
| `hci_frame_reassembly_failed` | `Frame reassembly failed (-84)`: corrupted HCI transport data |
| `hci_link_tx_timeout` | `link tx timeout`, `killing stalled connection` |
| `hci_unexpected_event` | `unexpected event for opcode 0x....` |
| `usb_transport_error` | `urb ... failed to resubmit` or `submission failed`, `usb_autopm_get_interface` / `set USB alt` / `set interface` failures: the adapter's USB link failed |
| `acl_unknown_handle` | ACL / SCO / ISO data for an unknown connection handle |
| `profile_connect_failed` | BlueZ `<profile> profile connect failed for <MAC>: <reason>` |
| `l2cap_data_error` | L2CAP data dropped, no credits, oversized packets |
| `controller_reset_failed` | a controller reset that failed or timed out (error) |
| `vendor_command_failed` | vendor commands that failed or timed out (MediaTek `wmt`, Intel `d0 move`, ...) |
| `page_timeout` | BlueZ `Page Timeout` (`ConnectionAttemptFailed`): the remote device never answered the connection attempt |
| `vendor_setup_failed` | a setup command of an Intel, Broadcom (`BCM:`), CSR, Marvell or Qualcomm adapter driver failed (reset and firmware-file lines are left to their own rules) |
| `soc_setup_failed` | a setup command of a Qualcomm (QCA) or MediaTek adapter driver failed (firmware-file lines are left to `firmware_load_failure`) |
| `hci_malformed_data` | `Malformed ... Event`, `unexpected cc ... length`, `corrupted ACL/SCO packet`: HCI data the kernel could not parse (warning) |
| `scan_or_advertising_failed` | the kernel could not change scanning or advertising (`failed to disable LE scan`, `Unable to add to allow list`, `start background scanning failed`, ...) (warning) |

The message wording was checked against the kernel's `net/bluetooth` and
`drivers/bluetooth` and BlueZ source. The tests build their sample lines from the real
format strings (placeholders filled in); they are not captured logs, so a rule can
still miss a variant that real hardware prints. Send such a line and the rule can be
extended.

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

## Web API

The same engine is available over HTTP, for a web front end. The CLI and library
need nothing beyond the standard library; only the API needs extra packages:

```bash
pip install -r requirements.txt
uvicorn src.web.main:app --port 8000        # interactive docs at /docs
```

```bash
curl -F "file=@sample_logs/dmesg_sample.log" http://localhost:8000/api/analyze   # -> 201 + JSON
curl http://localhost:8000/api/results/<analysis_id>                             # same JSON again
curl -OJ http://localhost:8000/api/results/<analysis_id>/report                  # Markdown report
```

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/health` | Status, rule count and the active limits |
| POST | `/api/analyze` | Upload a log (`multipart/form-data`, field `file`) |
| GET | `/api/results/{analysis_id}` | Fetch a stored result |
| GET | `/api/results/{analysis_id}/report` | Download the Markdown report |
| GET | `/api/results?limit=50&offset=0` | List saved analyses, newest first (`limit` 1-200) |
| DELETE | `/api/results/{analysis_id}` | Delete one analysis and its report (204, or 404) |

```bash
curl "http://localhost:8000/api/results?limit=10"                    # history, newest first
curl -X DELETE http://localhost:8000/api/results/<analysis_id>       # 204 No Content
```

**Where results are kept.** `python -m src.web` saves them in a SQLite database at
`~/.local/share/bluetooth-log-analyzer/analyses.db` (override with `BTLA_DB_PATH`), so
history survives restarts. Defaults: 30 days and 1,000 analyses; the oldest go first.
`BTLA_STORE_DIR` (one JSON file per result) is still supported, and `--in-memory` or a
plain `uvicorn src.web.main:app` keeps results in memory only (one hour, 100 results, lost
on restart). If both `BTLA_DB_PATH` and `BTLA_STORE_DIR` are set, the database wins.
The database folder is created owner-only (0700) and the file is 0600. The uploaded
log itself is never written to disk; the stored result holds the analysis, the findings,
up to `BTLA_MAX_RESULT_ENTRIES` parsed entries and the Markdown report.

**Storage accounting.** Each saved analysis records how much it counts against a storage
quota (`stored_bytes`): its stored result, report and findings text, plus a fixed allowance
for database overhead (2,048 bytes per analysis and 128 per finding). It is not the upload
size, which can be a third of what is stored. This release only *measures*; nothing is limited
yet. To see what a database holds, in each sense (logical data, pages in use, free pages, the
file, the write-ahead log, free disk), run `python -m src.storage report` (read-only; add
`--json` for scripts, or `--quota 512MiB` to see how many accounts a per-user limit would
hit). `python -m src.storage recount` repairs rows that are out of date. The report shows
sizes and counts only, never contents, emails or account IDs.

**Security note.** The app has no login, so the history list lets anyone who can reach
the API see, download and delete every saved analysis. That is fine for the default
`127.0.0.1`. The protections and their limits are listed in
[Security and privacy](#security-and-privacy) below; read them before opening the app
to anyone else. Delete an analysis with the endpoint above to remove it.

MAC addresses are masked by default; an upload can opt out with the form
field `redact=false`. Settings come from `BTLA_*` environment
variables. The full contract (response shapes, error codes, upload limits, CORS) is
in [docs/api-contract.md](docs/api-contract.md); it is versioned and will not change
silently.

## Accounts (optional)

By default there are no accounts, exactly as before. For a shared machine you can turn
on **sign-in, per-user history and an administrator role**:

```bash
export BTLA_AUTH_MODE=required            # needs the SQLite database (the default with python -m src.web)
python -m src.auth create-admin you@example.com   # asks for the password; never put a password on the command line
python -m src.web
```

- Everyone signs in with `POST /api/auth/login` and sends `Authorization: Bearer <token>`.
  Each analysis belongs to its uploader; other users (administrators included) get a
  `404` for it. An unauthenticated upload is refused with `401` before its body is read.
- The first administrator is made with the command above; administrators can then promote
  other accounts through the API. They manage accounts and read
  **counts-only** usage metrics (`/api/admin/users`, `/api/admin/metrics`); they cannot
  read other users' analyses, and no endpoint, metric or log line ever contains a
  password, token or reset code.
- Passwords use scrypt, sessions are random 256-bit tokens stored only as hashes, every
  sign-in failure looks the same, accounts lock after repeated wrong passwords, and
  sign-in, registration and password-reset calls are rate limited per client address
  (`BTLA_RATE_LIMIT_ATTEMPTS`, `BTLA_RATE_LIMIT_WINDOW_SECONDS`; `429` with `Retry-After`).
- `BTLA_REGISTRATION=open` lets anyone create a plain `user` account; the default `closed`
  leaves that to administrators.
- Analyses saved before accounts were enabled belong to nobody and stay hidden;
  `python -m src.auth adopt-old-analyses` assigns them to a user.

**Implemented and tested:** everything above, plus the password-reset flow and email
delivery over SMTP (`src/auth/smtp_mailer.py`).

**Password-reset email (optional).** Set these in the environment of the server, never in a
file in the repository:

```bash
export BTLA_SMTP_HOST=smtp.example.com
export BTLA_SMTP_FROM=noreply@example.com        # required with the host
export BTLA_SMTP_USERNAME=your-mail-account      # optional, but set together with the password
export BTLA_SMTP_PASSWORD=...                    # environment only; never printed or logged
# BTLA_SMTP_SECURITY=starttls (default, port 587) | ssl (port 465) | none (this machine only)
# BTLA_SMTP_PORT, BTLA_SMTP_TIMEOUT_SECONDS (default 10) are optional
```

The connection is always encrypted with the server's certificate checked, and it is never
downgraded to plain text. `none` is accepted only for a mail server on the same machine.
Without `BTLA_SMTP_HOST`, password reset answers `501 email_not_configured`. **Tested against a
fake and a local mail server, not against a real provider:** try it with yours. There is no
email one-time-code second factor.

Sending is deliberately limited: one reset email per account per minute, at most 4 sent at once
with 100 waiting (more are dropped and logged by count), ASCII addresses only, and an email that
the mail server delays past the code's lifetime arrives with an expired code. Details are in
`docs/api-contract.md`, section 3.7.

**Honest limits:** retention applies per user (so total storage can reach users × the cap; keep registration closed), stop older copies of the program before upgrading a database to accounts, no TLS, only a basic per-process rate limit on sign-in, registration and password reset (10 calls a minute per client address by default; `python -m src.web` ignores proxy headers, so behind a reverse proxy all clients share the proxy's address), the
database is not encrypted, and whoever controls the server can read the database. A
database used with accounts cannot be opened by an older version of the program (back it
up first). Do not expose this to the internet without TLS and a trusted reverse proxy.
Running it for other people (proxy requirements, backups, secrets, a checklist): `docs/deployment.md`.
Endpoints and examples: [docs/api-contract.md](docs/api-contract.md), section 3.7.

## Web app

The browser front end lives in `web/` (plain HTML, CSS and JavaScript, no build step;
details in [web/README.md](web/README.md)). One command starts the API and serves the
pages from the same server:

```bash
pip install -r requirements.txt
python -m src.web
# open http://127.0.0.1:8000/?mode=live
```

It listens on this computer only (`--port` changes the port; `--api-only` skips the pages).

**Which files are public.** The server does not serve the whole `web/` folder, only what the page
loads: `index.html`, `css/*.css`, `js/**/*.js`, the vendored chart library and font (with their
licences), and the demo fixtures in `mock/` (the page starts in demo mode). Everything else in
`web/` (tests, hand-off notes, the component-kit demo pages, the fixture generator, READMEs)
answers `404 not_found`, exactly like a file that does not exist. The list is
`PUBLIC_SITE_PATTERNS` in `src/web/site.py`; if the page gains a new kind of file (an image, an
icon), add its pattern there. `tests/test_site_exposure.py` fails if the page loads a file that is
not public, and fails if a file the page does not load is.
`--host` refuses any address other computers can reach unless you add `--allow-remote`,
and **even then there is no login**: see [Security and privacy](#security-and-privacy).

The two-terminal setup still works, for example when developing the front end:

```bash
uvicorn src.web.main:app --port 8000        # terminal 1: the analysis API
python3 -m http.server 8080 -d web          # terminal 2: the pages
# open http://localhost:8080/?mode=live&api=http://localhost:8000
```

Without `?mode=live` the app opens in a clearly labelled demo mode that shows recorded
analysis output instead of calling the API. CI runs the front end's unit tests and its
browser tests, both in demo mode and against the real API.

## Project structure

```
bluetooth-log-analyzer/
├── src/
│   ├── __main__.py     # python -m src
│   ├── analyzer.py     # pipeline + command-line interface
│   ├── collector.py    # live collection from journalctl / dmesg
│   ├── compare.py      # compare two analyses (N-1 vs N): new / fixed / worse (no web framework)
│   ├── compare_cli.py  # python -m src.compare_cli OLD.log NEW.log
│   ├── config.py       # limits and settings (BTLA_* environment variables)
│   ├── contract.py     # framework-free parts of the HTTP API contract
│   ├── detectors.py    # failure rules -> findings
│   ├── parser.py       # raw line -> LogEntry (+ severity)
│   ├── privacy.py      # MAC address masking
│   ├── reader.py       # log file -> LogEntry list, safe errors
│   ├── report.py       # Markdown report rendering and saving
│   ├── service.py      # validate + analyze an uploaded log (no web framework)
│   ├── stats.py        # summary statistics
│   ├── web/guard.py    # Host and Origin checks, anti-framing headers (no framework needed)
│   ├── web/admission.py # refuses surplus uploads (503 busy) before their body is read
│   ├── store.py        # in-memory result store; chooses the store (DB, files, memory)
│   ├── file_store.py   # optional on-disk result store (BTLA_STORE_DIR)
│   ├── storage/        # database-independent storage layer
│   │   ├── base.py               # repository interface, shared types, StorageError
│   │   ├── accounting.py         # what an analysis counts against a quota (no SQL)
│   │   ├── sqlite_accounting.py  # SQL twin of that, read-only size report, recount
│   │   ├── __main__.py           # python -m src.storage report | recount
│   │   ├── sqlite_migrations.py  # versioned schema
│   │   └── sqlite_repository.py  # SQLite repository (all SQL lives here)
│   └── web/            # FastAPI layer: app, upload size limiter, error mapping,
│                       #   site.py (serves web/), __main__.py (python -m src.web)
├── web/                # browser front end (by PLANY), see web/README.md
├── docs/api-contract.md          # the API contract for the web front end
├── tests/              # pytest tests for every module
├── .github/workflows/tests.yml   # CI: pytest on Python 3.10, 3.12, 3.13
├── sample_logs/        # synthetic, sanitized example logs
├── reports/            # generated reports (git-ignored)
├── requirements.txt    # web API dependencies
└── requirements-dev.txt
```

## Run the tests

```bash
python -m pytest -v
```

`requirements-dev.txt` installs the web dependencies too. Without FastAPI and httpx
the API tests (`tests/test_api.py`) are skipped and everything else still runs. One
test (unreadable file) is skipped when run as root, because root ignores file
permissions. CI also starts a real server and uploads a log to it.

## Security and privacy

This is a tool for one person on their own computer. By default it has **no authentication,
no authorization, no TLS and no rate limit**; the optional [accounts](#accounts-optional) add
sign-in, per-user history and a basic rate limit but still no TLS, and it is not a secure service to run on
a network or on the internet. What it does protect:

| Risk | Protection |
|---|---|
| Reachable from other computers by accident | Listens on `127.0.0.1` by default. `python -m src.web --host` refuses an address other computers can reach unless `--allow-remote` is given. Whichever way the server is started, it answers only requests whose `Host` header is `localhost`, `127.0.0.1` or `::1` (`BTLA_ALLOWED_HOSTS` changes the list), so even `uvicorn --host 0.0.0.0` serves nobody else |
| A website you visit reading your history (DNS rebinding) | The same `Host` check: a rebound page still sends its own name, and gets `403 forbidden` |
| A website you visit adding or deleting analyses | A `POST` or `DELETE` that carries an `Origin` header must come from an origin in `BTLA_CORS_ORIGINS` or from the app's own address; otherwise `403 forbidden`. A page on a *listed* origin can read why it was refused (the `403` carries CORS headers for listed origins only); any other site learns nothing from it |
| Wildcard CORS set to silence a browser error | `BTLA_CORS_ORIGINS=*` is refused unless `BTLA_ALLOW_ANY_ORIGIN=yes` is also set |
| The app framed inside another site (clickjacking) | `X-Frame-Options: DENY` and `Content-Security-Policy: frame-ancestors 'none'` on every response |
| Oversized uploads | 5 MiB byte limit enforced while the body streams (cut off before it is parsed); at most 200,000 lines (`BTLA_MAX_LINES`), checked before the file is split; lines over 4,096 characters are truncated; binary and non-UTF-8 files are refused |
| Many uploads at once | At most 4 uploads are handled at the same time (`BTLA_MAX_CONCURRENT_UPLOADS`). The next one is refused at once with `503 busy` and `Retry-After`, **before its body is read or buffered**. There is no queue of waiting uploads |
| Slow uploads holding those places | The body of `POST /api/analyze` must keep arriving: `408 request_timeout` after 30 s without data (`BTLA_UPLOAD_IDLE_TIMEOUT_SECONDS`) or when the whole body takes over 300 s (`BTLA_UPLOAD_TOTAL_TIMEOUT_SECONDS`). The place is freed whether the upload finishes, fails, times out, disconnects or is cancelled. Other endpoints have no such timeout |
| The raw log being stored | It never is: not in the database, the files, the report or the logs. Uploads are kept in memory, not in temporary files |
| MAC addresses | Masked as `<MAC>` by default (`AA:BB:CC:DD:EE:FF`, `AA-BB-...` and BlueZ's `dev_AA_BB_...`), including in file names. `redact=false` turns it off, adds an `unredacted` warning to the result, and **stores the raw addresses in the database or files and in the report** |
| Hostile file names | Directories, control, invisible and line-separator characters are removed; the name is only displayed, never used as a path |
| Injection into the report | Names and messages from the log are put inside code spans; the web app shows them as text, never as HTML |
| Leaks through errors and logs | API errors are fixed texts. The server log records an exception's type and the place in the code, never its message, so a log line, an address or a path never reaches it |
| The database being read by other users | The folder is created `0700`, the database and its `-wal` / `-shm` files `0600`. It is not encrypted |
| SQL injection and path traversal | Every query is parameterised; result IDs must be exactly 32 hex characters before they touch the database or a file name |

### What is not covered

- **No login by default.** With `BTLA_AUTH_MODE=off`, anyone who can reach the API can list, read and delete every saved
  analysis. `--allow-remote` and `BTLA_ALLOWED_HOSTS` only switch the safeguards off for the
  address you name; they add nothing in their place. Do not use them without a gateway
  that authenticates users and terminates TLS.
- **Masking is partial.** Addresses without separators, device names, user names, host
  names and paths inside log lines are not masked. Read a report before sharing it.
- **Data at rest is not encrypted**, and deleted rows can stay in the SQLite file until it
  is rewritten.
- **No rate limit or user quota.** Each upload is bounded (about 2.5 s of CPU and 40 to
  100 MB of process memory in the worst case measured here). With the default of 4 at once,
  uploads can hold roughly 4 x (5 MiB body + up to about 80 MB of analysis) of memory, a few
  hundred MB at most, and the surplus costs almost nothing because it is refused unread. A
  client can still keep all four places busy: each upload may take up to 300 s to arrive
  (and 30 s of silence is the most it may pause), so a handful of slow connections can make
  every other upload get `503 busy` for that long, and they can start again as soon as they
  are cut off. The timeouts bound that, they do not prevent it. A stalled upload has also
  started being parsed with the bytes received so far (only those bytes are held); it is
  never analysed or stored. The limits are per server process: running several `uvicorn`
  workers multiplies them. Requests still cost a connection and their headers until they
  are refused.
- **Other local users and programs.** Anyone who can already run code as you can read the
  database; the port can also be reached by other local accounts.
- **`/docs` and `/redoc`** load their page scripts from a public CDN. Leave them alone if
  that matters to you.
- **Not an audit.** These measures were tested here (see `tests/test_security.py` and
  the "Phase 3" tests in `tests/test_api.py`), but no outside review or penetration test
  has been done.

Real Bluetooth logs contain device MAC addresses. Save your own logs as
`sample_logs/<name>.private.log` so Git never commits them (`*.db` files are ignored
too), and keep the default MAC masking when sharing reports. The files in `sample_logs/`
are synthetic.

## Known limitations

- Logs saved without a priority (plain `dmesg`, `journalctl` short formats) fall
  back to keyword matching: "0 errors" is flagged as ERROR, and a real problem
  without a keyword shows as INFO. Save logs with `dmesg -x` or
  `journalctl -o json` to avoid this.
- When a priority exists it wins over the wording: a message that says "retrying"
  but was logged at notice level is INFO. The failure detectors still match on
  the text, so such a line is reported as a finding.
- Timestamps are kept as text exactly as logged; they are not converted to a
  common time zone, so entries from different sources are not merged by time.
- `dmesg` output is filtered by Bluetooth-related keywords, which can miss
  unusual driver names.
- The failure rules are written from the message formats in the Linux kernel and
  BlueZ source. A driver or firmware that words a failure differently is not
  matched; the rules file (`BTLA_RULES_FILE`) lets you add or change rules without
  editing code.
- The web app has no login unless you turn accounts on. It listens on this computer only by default; do not
  expose it to a network you do not trust (see [Security and privacy](#security-and-privacy)).
  The history list shows every saved analysis to anyone who can reach the API. `python -m src.web` keeps results for 30 days (at most
  1,000) in SQLite; with `--in-memory` or plain `uvicorn` they last one hour and are lost
  on restart. The database is not encrypted, and results saved before this feature are
  not migrated.
- The timeline chart needs absolute timestamps (`journalctl -o json` or
  `-o short-iso`); `dmesg` uptime stamps have none.

## Roadmap

- [x] Log line parser
- [x] Safe log file reader
- [x] Failure detectors
- [x] Summary statistics and MAC redaction
- [x] Markdown report generator
- [x] Command-line interface
- [x] Live collection (`journalctl`, `dmesg`)
- [x] Use structured severity (journald priority, `dmesg -x` / `-r`)
- [x] JSON output for automation
- [x] Continuous integration (tests on every push)
- [x] HTTP API and API contract for the web front end
- [x] Web app (upload, results, diagnostics, statistics, reports)
- [x] One-command run (`python -m src.web`) and optional saved results
- [x] Persistent analysis history (SQLite): list, reload and delete saved analyses
- [x] Accounts foundation: users, roles, admin API, per-user history, usage metrics (opt-in)
- [x] Rate limiting of sign-in, registration and password reset (basic, in memory)
- [x] Email delivery for password reset over SMTP (not yet tried against a real provider)
- [x] Build comparison (regression check): engine, API and command line
- [ ] Compare tab in the web app (in progress)
- [ ] Email one-time codes (second factor) and TLS for the web server itself
- [ ] Intelligent log classification
- [ ] AI-assisted troubleshooting
