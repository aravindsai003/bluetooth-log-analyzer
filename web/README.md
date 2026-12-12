# Bluetooth Log Analyzer: web frontend

Dashboard for the Bluetooth Log Analyzer: upload a log, see errors, warnings and
detected Bluetooth failures, browse and filter entries, view charts, read and
download the report.

Plain HTML, CSS and vanilla JavaScript (ES modules). The only dependency is
Chart.js 4.4.7 (MIT), **vendored** in `vendor/` so the app works offline.
There is no build step. Everything the frontend owns is under `web/`.

The API contract is **[`docs/api-contract.md`](../docs/api-contract.md)** (single
source of truth, owned by the backend). `web/API_CONTRACT.md` only points to it.

## Run it

ES modules need HTTP (not `file://`). From the repository root:

```bash
# terminal 1: the real backend
pip install -r requirements.txt
BTLA_CORS_ORIGINS=http://127.0.0.1:8765 python3 -m uvicorn src.web.main:app --port 8000

# terminal 2: the app
python3 -m http.server 8080 -d web
# open http://localhost:8080/?mode=live&api=http://localhost:8000
```

Port 8080 is already in the backend's default CORS list; `BTLA_CORS_ORIGINS` is
only needed for other origins (it is set above because the e2e tests serve the
app on `http://127.0.0.1:8765`).

Without the URL parameters the app starts in **mock mode**: an amber banner says
so, every result is badged `MOCK DATA`, downloads are named `...-MOCK...`, and an
uploaded file is *not* sent anywhere. Mock results are **real backend output
recorded earlier** (`mock/`, see below), not hand-made numbers. A file name
containing `large` selects a truncated sample with upload warnings, `json` the
journal JSON sample, `dmesg` the dmesg sample, anything else the journal sample.

Switching modes: Settings (top right), or `?mode=live&api=<base url>` (URL
parameters override saved settings). Leave the base URL empty when the backend
serves `web/` itself.

## What the frontend does with the contract

| Contract item | Frontend behaviour |
|---|---|
| `GET /api/health` → `limits.max_upload_bytes` | Client-side size check and the hint on the upload page. Falls back to 5,242,880 bytes if health is unavailable. The backend enforces the limit regardless. |
| `POST /api/analyze` (multipart `file`, `redact`) | The 201 response is the complete result and is shown directly (no second request). `GET /api/results/{id}` is used only to reopen the last analysis after a reload. |
| `entries_truncated`, `entries_total` | Visible notice, e.g. "Showing 2,000 of 14,310 entries (errors and warnings first)", saying it affects only the entries table and the charts built from entries; severity counts, findings and the report always cover the whole log. |
| `warnings[]` | Every `message` is shown (dashboard, entries, diagnostics, reports). |
| Error envelope `{"error": {code, message, details}}` | The backend's `message` is shown; `code` drives the title. 413 also shows `details.max_bytes`. 404 on results or report is shown as "This analysis has expired. Please upload the log again." |
| `redact` / `redacted` | Checkbox "Mask MAC addresses (default: on)"; the result shows a "MACs masked" or "MACs NOT masked" badge. The uploaded file name is always masked by the backend. |
| `Content-Disposition` on the report | Used as the download file name (`bluetooth-report-<8 chars>.md`); falls back to `report.filename`. |
| Log timestamps | Displayed as text exactly as logged. Only ISO-8601 ones are parsed, for the timeline. |

All API text is rendered with `textContent`, never as HTML. The file extension is
only a hint: an unusual one never blocks an upload, because the backend checks
the file content.

## Structure

```
web/
  index.html            app shell
  css/style.css         dark theme (tokens in :root)
  js/
    app.js              router, nav, header, settings dialog  (new section = one ROUTES entry)
    api.js              the ONLY module that talks to the backend / fixtures
    config.js           mode, base URL, fallback limit, timeouts
    model.js            pure logic: normalise, filter, sort, chart data (no DOM)
    state.js            limits, current analysis, filters
    ui.js               DOM helpers, error / warning / truncation notices
    dashboard.js  upload.js  results.js  diagnostics.js  charts.js  reports.js
  mock/                 recorded real backend output (generated, do not edit)
  vendor/               Chart.js (MIT)
  dev/make_mock_fixtures.py   regenerates mock/ from the real backend
  tests/                unit/ (Node) and e2e/ (Playwright)
  API_CONTRACT.md       pointer to docs/api-contract.md
```

Regenerate the mock fixtures after a contract change (never edit them by hand):

```bash
python3 web/dev/make_mock_fixtures.py     # starts the real backend itself
```

## Testing

```bash
# Unit tests (Node >= 20). On Node 22+ pass a glob; a bare directory is not accepted.
node --test "web/tests/unit/*.test.mjs"

# Browser tests (pip install playwright && playwright install chromium)
python3 web/tests/e2e/run_e2e.py                 # [MOCK] then [LIVE-BACKEND] (starts the real backend on port 8010)
python3 web/tests/e2e/run_e2e.py --skip-live     # [MOCK] only
python3 web/tests/e2e/run_e2e.py --skip-mock --live-url http://127.0.0.1:8000
    # [LIVE-BACKEND] against a backend you started (see "Run it"; it must allow CORS for http://127.0.0.1:8765)
```

| Suite | Data | Proves |
|---|---|---|
| `tests/unit/model.test.mjs` | recorded fixtures | normalising, truncation summary, filtering, sorting, timeline, chart data |
| `tests/unit/api.test.mjs` | stubbed `fetch` with the contract's response shapes | multipart request, every documented error code, expiry mapping, Content-Disposition file name, size limit from health, timeout |
| e2e `[MOCK]` | recorded fixtures, no backend | page load, navigation, validation, drag and drop, loading and error states, filters, charts, truncation notice, warnings, downloads, responsive layout |
| e2e `[LIVE-BACKEND]` | the real backend | direct HTTP checks of the backend against the contract, then real uploads through the UI: numbers equal `GET /api/results`, truncation, warnings, masking, real 400/404/413/415 errors, report download |

A few live checks fake one response on purpose (listed in the script's summary):
health with other limits, and failures the real backend does not produce on
demand (500, malformed JSON). They are labelled `[simulated]` or listed under
"Simulated".

## Known limitations

- Upload progress is a spinner (`fetch` has no upload progress events).
- Analysis is synchronous; a very large log may hit the 120 s client timeout (`js/config.js`).
- Entries are capped by the backend (default 2,000, errors first); the table shows up to 200 rows at a time with "show more".
- The timeline needs absolute ISO-8601 timestamps; dmesg uptime and syslog-style stamps are not plotted.
- No history list: the backend has none, so "latest analysis" is the last one opened in this browser, and results expire after about an hour.
- No authentication (none in the backend v1.0 either).
