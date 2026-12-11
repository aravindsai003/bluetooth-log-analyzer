# Bluetooth Log Analyzer: web frontend

Dashboard for the Bluetooth Log Analyzer: upload a log, see errors, warnings and
detected Bluetooth failures, browse and filter entries, view charts, read and
download the report.

Plain HTML, CSS and vanilla JavaScript (ES modules). The only dependency is
Chart.js 4.4.7 (MIT), **vendored** in `vendor/` so the app works offline.
There is no build step.

> **Status: frontend complete, backend integration NOT done.**
> The Python project has no HTTP API yet. The frontend is written against the
> *proposed* contract in [`API_CONTRACT.md`](API_CONTRACT.md) and runs on clearly
> labelled **mock data** until Account 1 confirms or changes it. See
> [Testing](#testing) for exactly what has and has not been verified.

## Run it

ES modules need HTTP (not `file://`). From the repository root:

```bash
python3 -m http.server 8080 -d web
# open http://localhost:8080
```

It starts in **mock mode**: an amber banner says so, every result is badged
`MOCK DATA`, and uploaded files are *not* sent anywhere. Pick a file name
containing `json` for the full sample, `dmesg` for the dmesg sample, anything else
for a sample in the *current partial* backend shape (this deliberately exercises
the "partial data" fallbacks).

## Connect to a backend

Settings (top right) → **Live**, enter the API base URL, **Save and test connection**.
Or use URL parameters: `http://localhost:8080/?mode=live&api=http://127.0.0.1:8000`
(they override saved settings). Leave the base URL empty when the backend serves
`web/` itself (same origin; no CORS needed). Otherwise the backend must send CORS
headers.

The backend must implement the four endpoints in [`API_CONTRACT.md`](API_CONTRACT.md):

```
GET  /api/health
POST /api/analyze                      (multipart: file, redact)
GET  /api/results/{analysis_id}
GET  /api/results/{analysis_id}/report
```

### Integration checklist (Account 1)

1. Review `API_CONTRACT.md`; confirm or amend it (open questions are marked there).
2. Implement the endpoints; at minimum the fields tagged **EXISTS** already match `render_json()`.
3. Add the **REQUESTED** fields (`entries`, `findings[].last_seen`, `analysis_id`, `schema_version`) to unlock the full entry table, per-source chart and category filter. Without them the UI shows an explicit "Partial data" notice.
4. Run the frontend tests against your server (see below) and fix mismatches on either side.
5. Only then update the contract status from "proposed" to "agreed".

A reference stub of the proposed contract, built on the existing analyzer, is in
`dev/contract_stub.py`. **It is not the backend**; it exists to test the frontend's
live code path early and as an executable example for Account 1:

```bash
python3 web/dev/contract_stub.py --port 8000     # serves the API and web/ (same origin)
# open http://127.0.0.1:8000/?mode=live
```

## Features

| Area | What it does |
|---|---|
| Dashboard | Entries, errors, warnings, info events, detected issues, latest-analysis summary. Empty state until an analysis exists; nothing hard-coded. |
| Upload | Click or drag and drop; type, empty-file and size (10 MB) checks; MAC-masking option; loading, error and completion states. |
| Log entries | Search, severity chips, category filter, sorting (menu or column headers), "show more" paging, empty/error states. |
| Diagnostics | Findings grouped by the categories the backend returns, with advice, first/last seen, and a jump to matching entries. |
| Statistics | Severity distribution, failure categories, errors and warnings by source, event timeline. A chart whose data is not supported says why instead of drawing something misleading. |
| Reports | Summary and findings, the backend's Markdown report, downloads (`.md` and results JSON). Mock downloads are named `…-MOCK`. |

Key behaviours: all log text is inserted as text (never HTML); latest analysis id is
remembered in `localStorage` (the API has no history endpoint); errors from the
network, timeouts, HTTP statuses and malformed responses each produce a specific message.

## Structure

```
web/
  index.html            app shell
  css/style.css         dark theme (tokens in :root)
  js/
    app.js              router, nav, header, settings dialog  (add a section = one ROUTES entry)
    api.js              the ONLY module that talks to the backend / fixtures
    config.js           mode, base URL, upload limits, timeouts
    model.js            pure logic: normalise, filter, sort, chart data (no DOM)
    state.js            current analysis + filters
    ui.js               DOM helpers
    dashboard.js  upload.js  results.js  diagnostics.js  charts.js  reports.js
  mock/                 MOCK fixtures generated from the real analyzer's output
  vendor/               Chart.js (MIT)
  dev/contract_stub.py  reference stub of the proposed contract (not the backend)
  tests/                unit/ (Node) and e2e/ (Playwright)
  API_CONTRACT.md
```

Mock fixtures were produced by running the existing analyzer on `sample_logs/`;
`mock-journal-json` and `mock-dmesg` additionally carry the REQUESTED fields and
`mock-legacy-shape` is today's exact `--format json` shape.

## Testing

```bash
# Unit tests (Node >= 20, no install needed)
node --test web/tests/unit/*.test.mjs

# Browser tests (Python + Playwright + Chromium)
pip install playwright && playwright install chromium
python3 web/tests/e2e/run_e2e.py
```

The e2e script starts its own servers and needs the repository root for the stub
(`BLA_REPO`, default: parent of `web/`).

| Suite | Data source | Proves |
|---|---|---|
| `tests/unit/model.test.mjs` | MOCK fixtures | normalising, filtering, sorting, timeline, chart data |
| `tests/unit/api.test.mjs` | stubbed `fetch` | request format, multipart body, error mapping, timeout, validation |
| e2e `[MOCK]` section | MOCK fixtures, static server | page load, navigation, file validation, drag and drop, loading/complete/error states, results rendering, search/filter/sort, charts, downloads, persistence, responsive layout |
| e2e `[CONTRACT-STUB]` section | `dev/contract_stub.py` | live code path: real multipart upload reaches a server, numbers match `GET /api/results`, report download, MAC redaction, HTML-in-logs is inert, HTTP 500/404, malformed JSON, unreachable backend |

**Not tested: Account 1's real backend.** It has no API yet. The stub shares the
analyzer library but is written by the frontend side to the same proposal, so
passing the `[CONTRACT-STUB]` section shows the frontend implements the proposal
correctly, not that the real backend does. Run `python3 web/tests/e2e/run_e2e.py --skip-mock --live-url http://host:port`
against the real server once it exists (the server must allow CORS; the test serves `web/` itself).

## Known limitations

- Upload progress is a spinner (no byte-level progress; `fetch` has no upload progress events).
- Analysis is assumed synchronous; very large logs may hit the 120 s client timeout (configurable in `js/config.js`).
- The client-side 10 MB limit and allowed extensions are placeholders until the backend limits are known.
- Log entries render up to 200 rows at a time with "show more" (no virtual scrolling).
- The timeline needs absolute ISO-8601 timestamps; dmesg uptime and syslog-style stamps are not plotted (see contract notes).
- No authentication, no multi-analysis history, no AI-assisted troubleshooting (out of scope for v1; the structure leaves room for them).
