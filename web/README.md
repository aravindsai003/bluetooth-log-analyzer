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
parameters override saved settings, but a link can only name a local address; see Security and privacy). Leave the base URL empty when the backend
serves `web/` itself.

## What the frontend does with the contract

| Contract item | Frontend behaviour |
|---|---|
| `GET /api/health` → `limits.max_upload_bytes` | Client-side size check and the hint on the upload page. Falls back to 5,242,880 bytes if health is unavailable. The backend enforces the limit regardless. |
| `POST /api/analyze` (multipart `file`, `redact`) | The 201 response is the complete result and is shown directly (no second request). `GET /api/results/{id}` is used only to reopen the last analysis after a reload. |
| `entries_truncated`, `entries_total` | Visible notice, e.g. "Showing 2,000 of 14,310 entries (errors and warnings first)", saying it affects only the entries table and the charts built from entries; severity counts, findings and the report always cover the whole log. |
| `warnings[]` | Every `message` is shown (dashboard, entries, diagnostics, reports). |
| Error envelope `{"error": {code, message, details}}` | The backend's `message` is shown; `code` drives the title. 413 also shows `details.max_bytes`. 404 on results or report is shown as "This analysis has expired. Please upload the log again." |
| `GET /api/results?limit=50&offset=0` → `{items, total, limit, offset}` | The **History** page lists the backend's saved analyses (file, date, expiry, entries, errors, warnings, findings, MAC masking), 50 per page with Previous/Next, in the order the backend returns them. Nothing is stored in the browser. A backend without this endpoint (404/405) gets the message "This backend does not offer analysis history". |
| `DELETE /api/results/{id}` | The History **Delete** button asks for confirmation inline, sends the request, and reloads the list. HTTP 204 is success; 404 is shown as "already deleted or has expired". Deleting the open analysis closes it. |
| `redact` / `redacted` | Checkbox "Mask MAC addresses (default: on)"; the result shows a "MACs masked" or "MACs NOT masked" badge. The uploaded file name is always masked by the backend. |
| `Content-Disposition` on the report | Used as the download file name (`bluetooth-report-<8 chars>.md`); falls back to `report.filename`. |
| Log timestamps | Displayed as text exactly as logged. Only ISO-8601 ones are parsed, for the timeline. |

All API text is rendered with `textContent`, never as HTML. The file extension is
only a hint: an unusual one never blocks an upload, because the backend checks
the file content.

## Security and privacy (frontend)

What the page does, and what it cannot do. Backend facts are those of
`docs/api-contract.md` section 8; nothing here adds a guarantee to the backend.

- **Untrusted text is always text.** Log messages, finding titles, warnings, file names and the
  report are put on the page with `textContent` / text nodes (`h()` in `js/ui.js`); there is no
  `innerHTML` anywhere in `js/`. File names are also cleaned for display (`js/safe.js`: control,
  zero-width and direction-switching characters removed, length bounded). Log text itself is shown
  as received; CSS `unicode-bidi: isolate` keeps any direction characters in it inside their cell.
- **Content-Security-Policy** (meta tag in `index.html`): scripts and styles only from this origin, no
  inline script, no plugins, no form posts, no `<base>`. `connect-src` allows this origin,
  `localhost` / `127.0.0.1` on any port, and `https:` (see next point). IPv6 `[::1]` is not allowed;
  use `localhost`. If the page is served with its own CSP header, the stricter of the two applies.
- **Where uploads go** (`parseApiBase` in `js/config.js`): empty (this origin), `localhost` and
  `127.x.x.x` are used as they are. Plain `http://` to any other host is refused. An `https://` server
  that is not this computer is used only after you approve that exact origin in Settings; a link
  (`?api=`) can never add one. Credentials, query strings and fragments in the address are refused.
  When the address is not usable the header says "API address blocked" and **nothing is sent**; the
  page never falls back to another address. Requests use `cache: no-store`, `redirect: error` (an API
  that redirects cannot move an upload elsewhere) and no `Referer`.
- **Download names.** A report or JSON is saved only under a plain name (`A-Z a-z 0-9 . _ -`, starts
  with a letter or digit, at most 100 characters, no `..`). Anything else the backend sends falls
  back to `bluetooth-report-<first 8 id characters>.md`. The name shown equals the name saved.
- **Browser storage.** `localStorage` holds only settings: mode, API address and the approved remote
  origin (`bla.*`). The id of the last analysis is kept in `sessionStorage` (this tab only, gone when
  it closes; an id kept in `localStorage` by an older version is removed). Results, log text and file
  names are never stored in the browser, never put in the page URL, and never written to the console.
  Error messages show the server's address, not result paths or ids, and a response body that is not
  the documented error envelope is not echoed.
- **Privacy indicators.** LIVE and MOCK badges follow the real mode; a non-local server shows
  REMOTE API. Turning MAC masking off shows a warning before the upload; an unmasked result carries a
  notice on Dashboard, Log entries, Diagnostics and Reports. History (live) says that analyses are
  saved by the backend, not by the browser, that Delete removes the analysis, findings and report for
  good, that version 1.0 has no sign-in (anyone who can reach the backend can list, open and delete),
  and that unmasked analyses are saved with real MAC addresses.

Not covered by the frontend: transport security of an `http://localhost` backend, authentication,
encryption at rest, and who else can reach the backend. These belong to the backend and its host.

### If the backend refuses or cannot be reached

The backend (Phase 3) checks the `Host` and `Origin` of requests. The page shows the backend's own
message plus a hint; these are the causes:

| What you see | Cause | Fix (on the backend) |
|---|---|---|
| "Request refused by the backend" + `BTLA_ALLOWED_HOSTS` hint (HTTP 403, `reason: host`) | the page or API was opened under a name the backend does not answer to | open it through `localhost` / `127.0.0.1`, or list the name in `BTLA_ALLOWED_HOSTS` |
| "Request refused by the backend" + `BTLA_CORS_ORIGINS` hint (HTTP 403, `reason: origin`) | an upload or delete came from a page whose origin is not listed | list the page address in `BTLA_CORS_ORIGINS` (the e2e runner sets `http://127.0.0.1:8765`) |
| "Backend unreachable" although it is running, with a CORS error in the browser console | the **origin** refusal from a page whose origin is not listed: the backend deliberately sends no CORS headers to an unlisted origin, so the browser hides the answer and the page can only point at `BTLA_CORS_ORIGINS`. (A **host** refusal is readable when the page's origin is listed.) | add the page address to `BTLA_CORS_ORIGINS` |
| "File too large" + "up to N lines" (HTTP 413, `max_lines`) | more lines than the backend accepts (default 200,000); the byte limit is checked in the page first, the line limit only by the backend | split the log |
| "The backend is busy" (HTTP 503, `busy`, `Retry-After`) | as many uploads as `BTLA_MAX_CONCURRENT_UPLOADS` (default 4) are being handled; the refused one was not read or stored | wait a few seconds and press **Try again**: the file stays selected. The page shows the backend's `Retry-After` (exposed to cross-origin pages since backend 62b76d2); if the header is missing or invalid it says 2 seconds |
| "The upload timed out" (HTTP 408, `request_timeout`, `reason` idle or total) | no data reached the backend for 30 s (`BTLA_UPLOAD_IDLE_TIMEOUT_SECONDS`), or the whole upload took over 300 s (`BTLA_UPLOAD_TOTAL_TIMEOUT_SECONDS`); nothing was analysed or stored | check the connection and press **Try again**: the file stays selected. The page never retries by itself |
| red "NOT ENCRYPTED" banner | the page and backend are served over plain `http` from another computer (`python -m src.web --allow-remote`) | use `localhost`, or put https in front; the backend has no login either |

## Structure

```
web/
  index.html            app shell
  css/style.css         the one stylesheet today: dark theme, colour/size tokens in :root, all components,
                        the phone layout (max-width 860px / 700px) and the Phase 3 notices. No light theme yet.
  js/
    app.js              router, nav, header, settings dialog  (new section = one ROUTES entry)
    api.js              the ONLY module that talks to the backend / fixtures
    config.js           mode, base URL, fallback limit, timeouts
    safe.js             display cleaning for file names and messages; download-name rules
    history.js          History page: list, open, download report, delete, paging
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
| `tests/unit/security.test.mjs` | stubbed `fetch` and storage | API address policy (local, remote, http, credentials, links, approval), requests refused when blocked, request options, file-name display and download-name rules, Content-Disposition, no echo of raw error bodies, session-only last id |
| e2e `[SECURITY [simulated]]` | a **faked** backend serving HTML/script payloads, hostile names, a redirect and foreign origins | nothing executes and no element is created from hostile content, safe download names, storage/URL/console hygiene, redaction warning and unmasked notices, history privacy statements, blocked and approved API origins, CSP. Proves the page only |
| e2e `[MOCK]` | recorded fixtures, no backend | page load, navigation, validation, drag and drop, loading and error states, filters, charts, truncation notice, warnings, downloads, responsive layout |
| `tests/unit/history.test.mjs` | stubbed `fetch` with the agreed list/delete shapes | list and delete calls: paging parameters, empty list, malformed bodies, 204/404/405/500, network errors, id validation; row and paging helpers |
| `tests/unit/history-mock.test.mjs` | recorded fixtures, `fetch` limited to local files | mock list built from the recordings, paging, simulated delete (nothing leaves the machine) |
| e2e `[MOCK/history]` | recorded fixtures | History page in mock mode: loading, MOCK labelling, rows, Open, report download, inline delete confirmation, simulated delete, empty and error states, upload workflow unchanged |
| e2e `[LIVE-BACKEND/history-ui [simulated]]` | history endpoints **faked by the test** (route interception) | paging over 120 fake items, delete 204/404/500, list errors, empty list, expired Open. Proves the page logic only |
| e2e `[LIVE-BACKEND/history]` | the real backend | contract checks for list and delete, CORS preflight for DELETE, then Open, report download, delete and paging through the UI. **Reported as NOT RUN when the backend has no `GET /api/results`** |
| e2e `[LIVE-BACKEND]` | the real backend | direct HTTP checks of the backend against the contract, then real uploads through the UI: numbers equal `GET /api/results`, truncation, warnings, masking, real 400/404/413/415 errors, report download |

A few live checks fake one response on purpose (listed in the script's summary):
health with other limits, and failures the real backend does not produce on
demand (500, malformed JSON). They are labelled `[simulated]` or listed under
"Simulated".

## CSS architecture

**Today:** one file, `css/style.css`, linked from `index.html`. It holds the dark theme (colour,
spacing and font tokens as custom properties on `:root`), every component, the responsive rules
(the sidebar becomes a drawer under the top bar below 860px; History rows become labelled cards
below 700px) and the Phase 3 notices. There is no light theme and no user-selectable theme yet.
Because of the Content-Security-Policy (`style-src 'self'`) styles live in `.css` files, never in
`style=""` attributes or `<style>` blocks.

**Planned (not integrated, needs ORACLE's approval):** ATLAS's UI foundation splits this into
`css/tokens.css` (design tokens, dark and light), `css/a11y.css` (focus, contrast, reduced motion),
`css/fonts.css` (self-hosted fonts) next to the existing `style.css`, plus `js/theme.js` and
`js/theme-init.js` for a saved `dark` / `light` / `system` preference (`bla.theme`, event
`bla:themechange`). Until that bundle is merged, this file describes the code as it is.

## Known limitations

- Security: see "Security and privacy". Markup in log text is shown literally; log text with direction characters is isolated per cell but not rewritten. The File object of the last upload stays in memory until another file is chosen or the tab is closed.

- Upload progress is a spinner (`fetch` has no upload progress events).
- Analysis is synchronous; a very large log may hit the 330 s client timeout (`js/config.js`; kept above the backend's 300 s upload limit so its 408 arrives first).
- Entries are capped by the backend (default 2,000, errors first); the table shows up to 200 rows at a time with "show more".
- The timeline needs absolute ISO-8601 timestamps; dmesg uptime and syslog-style stamps are not plotted.
- History shows only what the backend still holds. How long that is depends on the backend: `GET /api/health` reports `result_ttl_seconds` (1 hour for a plain `uvicorn` run, 30 days when saved results are on, as with `python -m src.web`), and the page shows it. "Latest analysis" on reload is remembered by id for the current tab only (`sessionStorage`).
- History mock mode lists the bundled samples only; their `expires_at` is empty because the recordings have none, and a mock "delete" only hides a sample until the page is reloaded.
- Deleting from History needs the backend's CORS settings to allow `DELETE` when the app is served from another origin (not needed with `python -m src.web`, which serves both from one origin).
- No authentication (none in the backend v1.0 either).

## Accounts (optional)

Used only in **Live** mode, and only when the backend reports `auth_mode: "required"` in
`GET /api/auth/config` (contract section 3.7, `BTLA_AUTH_MODE=required`). With accounts off (the
default, or an older backend that answers 404) nothing changes. Mock mode never shows sign-in
screens and nothing about accounts is simulated.

| Page | Route | Who |
|---|---|---|
| Sign in | `#/login` | signed out |
| Create account | `#/register` | signed out, only if the backend says `registration: "open"` |
| Reset password | `#/reset` | signed out; shows a form only if `password_reset_available` is true (this project ships no email provider) |
| Account (change password, sign out) | `#/account` | signed in |
| Administration (usage counts, create/disable/promote/delete accounts) | `#/admin` | administrators |

- The session token is kept in memory and `sessionStorage` (gone when the tab closes), never in
  `localStorage`, a URL or a log, and is sent (`Authorization: Bearer`) only to the API origin that
  issued it and never to the public endpoints. Changing the API address in Settings signs you out.
- A `401 unauthorized` from any call ends the session and returns to the sign-in page with a notice.
- Hiding a page is a convenience; the backend enforces roles (`403 forbidden`, `admin_required`).
- `js/session.js` (session, settings), `js/auth.js` (screens), `js/admin.js`, account calls in `js/api.js`;
  styles in `css/auth.css` (theme variables only).
- Tests: `tests/unit/auth.test.mjs`; browser group `LIVE-AUTH` runs against a real backend started
  with accounts on. Run it with `BTLA_AUTH_REPO=<checkout that has src/auth>`; without it the group
  is reported as NOT RUN.
