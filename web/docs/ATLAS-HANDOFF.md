# Frontend technical handoff for ATLAS (before the major UI transformation)

From NEXUS (frontend integration, auth/security, tests). Written against master `be8e91e` plus the changes on branch
`feature/nexus-frontend-quality-audit`. Everything here was checked in the repository, not remembered. Read
`css/INTEGRATION.md` and `css/README.md` (yours) first; this file adds what the audit found and what the tests pin.

## 1. What the application is

A static site (no build step, no framework): `web/index.html` + ES modules + vendored Chart.js + Inter. It talks to the Python
backend through `docs/api-contract.md` (TITAN's). It has two data modes: `?mode=mock` (recorded fixtures in `web/mock/`, labelled MOCK
everywhere) and live. Accounts are optional on the backend (`BTLA_AUTH_MODE=off|required`); the page asks `/api/auth/config`.

### Pages and navigation (`ROUTES` in `js/app.js`, hash router `#/<id>`)

| Route | Label | Scope | Module | Notes |
|---|---|---|---|---|
| dashboard | Dashboard | data | `dashboard.js` | stat cards + latest analysis |
| upload | Upload log | data | `upload.js` | drop zone, masking switch, states: idle/ready/busy/error/done |
| history | History | data | `history.js` | list, paging, open, delete (confirm), report download |
| results | Log entries | data | `results.js` | search, severity chips, category filter, sort, table |
| diagnostics | Diagnostics | data | `diagnostics.js` | findings and first errors |
| charts | Statistics | data | `charts.js` | Chart.js canvases (colours read from tokens at draw time) |
| reports | Reports | data | `reports.js` | Markdown report view + download |
| compare | Compare | data | `compare.js`, `compare-model.js` | two upload slots, progress, verdict, problems table, areas, severity table, example lines, notes, report download (see below) |
| login / register / reset | Sign in / Create account / Reset password | guest | `auth.js` | reset is hidden from the menu |
| account | Account | user | `auth.js` | change password, sign out |
| admin | Administration | admin | `admin.js` | users table, metrics (counts only) |

**Compare tab (`#/compare`, `js/compare.js`).** Class names ATLAS styles (`css/compare.css`, not written yet; the `<link>` is NOT in `index.html` until the file exists, so no page requests a missing stylesheet): `.cmp .cmp-slot .cmp-slot--baseline .cmp-slot--candidate .cmp-verdict .cmp-verdict--pass .cmp-verdict--fail .cmp-summary (a `<table>`) .cmp-stat (its rows) .cmp-stat-value .cmp-stat-group .cmp-stat--new .cmp-stat--fixed .cmp-stat--still .cmp-stat--worse .cmp-stat--better .cmp-stat--same .cmp-table .cmp-badge .cmp-badge--new .cmp-badge--fixed .cmp-badge--worse .cmp-badge--better .cmp-badge--same .cmp-areas .cmp-notes .cmp-example .cmp-empty`, plus `.cmp-slots` (wrapper of the two slots) and `.cmp-progress`. The page also reuses existing classes (`panel`, `dropzone`, `file-info`, `table`, `table-wrap`, `state-box`, `upload-actions`, `badge sev-*`).
Test hooks to keep: ids `#compare-view #cmp-baseline-file #cmp-candidate-file #cmp-baseline-label #cmp-candidate-label #cmp-redact #cmp-run #cmp-retry #cmp-progress #cmp-error #cmp-verdict #cmp-names #cmp-reasons #cmp-summary #cmp-problems #cmp-areas #cmp-severity #cmp-examples #cmp-notes #cmp-unmatched #cmp-warnings #cmp-report #cmp-download #cmp-mock-note #cmp-baseline-info #cmp-candidate-info #cmp-baseline-uploaded`; attributes `data-verdict=pass|fail`, `data-stat=<key>` (a `<tr>` of the summary table with a `.cmp-stat-value` cell), `data-rule data-status data-trend` on problem rows, `data-level` on severity rows, `data-step data-state` on progress items. The two scrollable tables are `.table-wrap` regions with `tabindex="0"` (axe requires it); keep that when restyling.

Shell (all in `index.html`, filled by `app.js`): skip link, `#sidebar` (`#nav`), top bar (`#menu-btn`, `#current`, `#health`, `#user-chip`,
`#signout-header`, `#settings-btn`), `#mode-banner` (role=region "Notices"), `#main` (`data-route` is set to the active route), `dialog#settings`.
Phone layout: the sidebar becomes a drawer opened by `#menu-btn`.

## 2. Architecture in one screen

- `app.js` router, shell, Settings dialog, boot; `state.js` the current analysis + filters; `api.js` every HTTP call (the **only** place that
  uses `fetch`); `session.js` token + user + the **session generation**; `config.js` mode/API base; `model.js` result validation/normalising;
  `ui.js` shared DOM helpers (`h()`, `stateBox`, `describeError`, badges); `safe.js` text sanitising.
- DOM is built with `h()` (never `innerHTML`). Page text comes from the backend only through `textContent`.
- CSS load order: `style.css` (`@import` tokens, a11y, fonts, icons, components) then `auth.css`. `theme-init.js` runs in `<head>` before CSS and sets
  `html[data-theme]`; `theme.js` owns the preference afterwards (`bla.theme`: system | light | dark; **default dark**).
- CSP (meta in `index.html`): `default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self' data:; connect-src 'self'
  http://localhost:* http://127.0.0.1:* https:`. So: no inline `<script>`, no `style=""` attributes or `setAttribute('style')` (`el.style.x = ...` is fine),
  no `data:` fonts, no external fonts/CDNs. The test suites fail on any CSP console error.

## 3. UI kit (`css/kit/index.html`, serve `web/` statically and open it)

Sections: colour tokens, typography, spacing/radius, buttons, form fields, badges/notices/states, cards and table, dialog and toast,
authentication layout (preview), admin area layout (preview). **Used by the app today:** tokens, `.btn*`, `.input`, `.badge`, `.notice*`,
`.state-*`, `.stat-card`, `.table*`, `.chip`, `.segmented*` and `.form-field*` (only in the theme control). **In the kit only, not used by any page:**
`.input-group`, `.otp`, `.auth-shell/.auth-card/.auth-brand/.auth-title/.auth-sub`, `.form-links`, `.admin-tag`, `.skeleton`, `.toast`. The
account screens (`js/auth.js`, `css/auth.css`) have their own markup (`.field`, `.auth-links`, ...): adopting the kit's auth layout means changing
`auth.js` markup (NEXUS) in step; ask first.

## 4. Theme integration rules (unchanged, restated)

1. Colour comes from tokens only. A new colour is a new token in **both** themes (`tokens.test.mjs` enforces parity and rejects undefined `var(--x)`).
2. Canvas charts cannot follow CSS: `charts.js` re-reads tokens when drawn and `app.js` redraws the Statistics view on `bla:themechange`.
3. Dark stays the default (`DEFAULT_PREFERENCE = 'dark'` in `theme.js`, and the same literal in `theme-init.js`; a unit test keeps them equal). Changing
   it to `system` is COMMANDER's decision.
4. The theme is a browser preference, not session data: signing out does not reset it.
5. Never reuse a class name the other side styles (see `css/INTEGRATION.md`). The audit found these classes styled in more than one file;
   they currently work because of load order, so keep the order or merge deliberately:
   `.btn` (a11y, components, style), `.input` (a11y, auth, components, style), `.notice-error/.notice-success` (auth overrides the border colour,
   style gives the tint), `.row-actions` (auth, style), `.chip`, `.badge`, `.dropzone`, `.nav-link`, `.stat-card`, `.state-box` (a11y adds to style).

## 5. Auth / session boundaries (do not change without NEXUS and ORACLE)

- Token lives in memory and `sessionStorage['bla.session']`, bound to the API origin; it is sent only to that origin and never on `auth: false` calls.
- **Session isolation**: `session.js` `sessionGeneration()` increments on sign-in and sign-out. `state.js` `loadAnalysis`, `upload.js` `startAnalysis` and
  `api.js` (401 handling) compare the generation and drop anything from an earlier person. `app.js` calls `resetUpload()` and `resetHistory()` on every
  session change. If a transformation re-renders pages, keep these calls and never cache per-person data in module variables that survive sign-out.
- The "Your sign-in ended" notice (`setSignInNotice`) is kept until the next sign-in. Route scopes (`data|guest|user|admin`) are enforced by `allowed()` in `app.js`;
  hiding a menu item is cosmetic, the backend enforces the real boundary.
- Do not add third-party scripts, analytics, fonts from a CDN, or anything that logs tokens/URLs with ids.

## 6. Files

**ATLAS may change freely (visual layer):** `css/tokens.css`, `css/a11y.css` (additive), `css/fonts.css`, `css/icons.css`, `css/components.css`, `css/kit/*`,
`css/style.css` (layout and look; keep the selectors below), `vendor/fonts/*`, `css/README.md`, `css/INTEGRATION.md`, `js/theme.js`, `js/theme-init.js`,
`js/components/*`, `tests/unit/theme.test.mjs`, `tests/unit/tokens.test.mjs`.

**Change only together with NEXUS (markup, behaviour, tests depend on them):** `js/*.js` other than the theme files, `index.html`, `css/auth.css`,
`tests/e2e/run_e2e.py`, `tests/unit/auth.test.mjs` and the other unit tests, `mock/*`.

**Do not touch:** backend (`src/`, `docs/api-contract.md`), `vendor/chart.umd.js` (vendored), `mock/*.json` fixtures (real backend output).

**Hooks the tests pin (renaming one breaks the suite on purpose):** ids `#main #nav #sidebar #menu-btn #settings-btn #settings #mode-banner #health
#user-chip #signout-header #file-input #analyze-btn #redact #upload-success #history #history-table #entries-table #login-form #register-form
#admin-users #admin-metrics #cfg-theme`, form summaries `#<form>-error` and submit `#<form>-submit`, attributes `[data-ready=true] [data-route=<id>]
[data-action=open|delete|confirm-delete|download] [data-id] [data-chart-ready=true]`, classes `.state-error .state-empty .state-loading .row-error`, roles
(`role=alert|status|region`), and the `aria-level="2"` on state-box headings. Restyle them freely; keep the names.

## 7. Known issues at this commit

| # | Severity | Issue | Owner |
|---|---|---|---|
| 1 | Medium (fixed on this branch) | `.view-sub` (file name + badges under a page title) could not wrap: 12px sideways scroll at 360px, and **650-690px** with a long file name that has no break points (underscores). Fix: `flex-wrap`, `min-width: 0`, `overflow-wrap: anywhere` on `.view-sub` (marked "NEXUS audit fix" in `style.css`); regression checks added. Please keep it in any rewrite. | ATLAS to acknowledge |
| 2 | Low-Medium (open) | Dark theme: while the mouse is over an error log row, the ERROR badge text contrast is **4.33:1** (< 4.5:1): the `--row-hover` tint lifts the background under the 15% `--error` tint. Light theme passes. Needs a token/tint tweak; the e2e suite reports it as a KNOWN ACCESSIBILITY DEVIATION until fixed (then it becomes an ordinary check automatically). | ATLAS |
| 3 | Low | `components.css` header still says "Nothing in the current pages uses them yet": `.segmented` and `.form-field*` are used by the theme control. Several kit components are unused (section 3). | ATLAS |
| 4 | Low | `style.css` still has colours that bypass tokens: `rgba(224,160,48,..)` (privacy notice, remote badge), `rgba(220,70,70,..)` (blocked banner), `color: #fff` (noscript note). They pass axe in both themes (scanned) but do not follow theme changes. | ATLAS (token the amber/red tints) |
| 5 | Low | Design tokens `--space-*`, `--text-*`, `--leading-*`, `--weight-*`, `--radius-full`, `--z-sidebar`, `--z-skip`, `--border-width`, `--duration-base`, `--text-faint` are defined but no stylesheet uses them yet (expected for a foundation; the transformation can adopt them). `--chart-1..8` are used by `charts.js`. | info |
| 6 | Low | `style.css` loads five files with `@import`, so the browser only discovers them after `style.css` has arrived: one extra round trip before first paint, then the font a third. Measured with a fixed 150ms server delay per stylesheet/font: `style.css` at 44ms, the five imports at 204ms, the font at 379ms, first contentful paint 380ms (no flash of unstyled content, the render waits for the imports). Listing them as `<link>` tags in `index.html` would remove one round trip (not measured). Optional; a one-line edit NEXUS can make. | ATLAS/NEXUS |
| 7 | Info | The kit page (`css/kit/index.html`) is served wherever `web/` is served; it is not linked from the app. Decide whether it ships to production. | ORACLE |

Not covered by automation (needs a person): screen readers, real phones/other browsers, light-theme visual judgement, canvas chart readability. See
`tests/MANUAL_QA.md`. No manual screen-reader testing has been done by NEXUS.

## 8. Test commands

```sh
node --test "web/tests/unit/*.test.mjs"                                   # unit (theme, tokens, auth, api, model, ...)
python3 web/tests/e2e/run_e2e.py --skip-live                              # mock, simulated security/error statuses, theme, a11y (needs Playwright)
BTLA_AUTH_REPO=$PWD BLA_REPO=$PWD python3 web/tests/e2e/run_e2e.py       # everything incl. real backend, accounts, cross-session, reset-mail, rate limit
BTLA_AUTH_REPO=$PWD python3 web/tests/e2e/run_e2e.py --only-cross-session # quick: cross-session, reset-mail, error statuses, theme, a11y groups
```

axe-core is test tooling only: `BLA_AXE_JS=/path/to/axe.min.js` (or `npm install axe-core` beside the repo, or a global install); without it the a11y groups
run their overflow checks and print NOT RUN for the axe scan. The runner starts its own backends on ports 8022-8025 and a static server on 8765; groups that need
a backend print NOT RUN when `BTLA_AUTH_REPO` is not set.

**Before you hand a transformed UI back:** run the full command, then `tests/MANUAL_QA.md`. A failing a11y/overflow check is a regression: fix the CSS, do not edit the test.
