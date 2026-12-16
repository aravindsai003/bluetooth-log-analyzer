# Theme and design-foundation integration handoff

From ATLAS (UI/UX) to NEXUS (frontend) and ORACLE (review). Companion to `README.md` in this folder (token reference).

**State of the branch:** the foundation is in, and **nothing is wired**. `index.html`, `app.js` and `charts.js` are untouched, so the
app is dark and behaves exactly as before. Wiring is 14 added lines across those three files, all given below. Everything in this
document was run, not just written: the diffs were applied to a scratch copy, then to a scratch merge with
`feature/frontend-security`, and the results are in section 9.

## 1. How theme initialisation works

Two cooperating pieces, one source of truth (`html[data-theme]`, set to `dark` or `light`):

| Piece | When it runs | Job |
|---|---|---|
| `js/theme-init.js` (classic script) | synchronously in `<head>`, before the stylesheet, so before first paint | read `bla.theme`, resolve it, set `data-theme`. Prevents a wrong-theme flash |
| `js/theme.js` (ES module) | at boot, then for the life of the page | same resolution (a test proves they agree on 56 input combinations), plus: save a choice, follow the OS live, sync other tabs, announce changes |

Preference is `system | light | dark`, stored in `localStorage["bla.theme"]`. **No saved value, or an invalid one, means `dark`**
(`DEFAULT_PREFERENCE`). Nothing is written to storage until someone chooses. CSS never looks at `prefers-color-scheme`.

## 2. `index.html` (shared file: ORACLE approval needed)

One line, in `<head>`, **after** any `<meta>` tags (including the CSP meta) and **before** the stylesheet link:

```diff
   <title>Bluetooth Log Analyzer</title>
+  <script src="js/theme-init.js"></script>
   <link rel="stylesheet" href="css/style.css">
```

- Keep `<meta name="color-scheme" content="dark">`: both scripts update its `content` to the active theme.
- Must be a plain `<script>` (not `type="module"`, not `defer`/`async`): it has to block parsing to beat first paint.
- Without this line the app still works; it is simply always dark.

## 3. `app.js` (NEXUS)

Three additions: one import, and two statements at the start of `boot()`:

```diff
 import { refreshLimits, restoreLast, state, subscribe } from './state.js';
+import { initTheme, onThemeChange } from './theme.js';
 import { renderUpload } from './upload.js';
@@ function boot() {
+  initTheme();
+  // Charts paint colours into a <canvas> when they are drawn, so they must be redrawn on a theme change.
+  // Every other view is plain DOM styled by CSS variables and updates by itself.
+  onThemeChange(() => {
+    if (currentRoute().id === 'charts') renderView();
+  });
   $('#settings-btn').addEventListener('click', openSettings);
```

- `initTheme()` goes **before** the first `renderView()`. It is idempotent.
- Re-rendering only the Statistics view is deliberate: re-rendering every view would run `renderView()` under an open Settings dialog
  for no benefit. (Verified: switching theme on Log entries leaves the view's DOM untouched.)
- Do not set `data-theme` anywhere else, do not read or write `bla.theme` outside `theme.js`, and do not put theme state in `state.js`.
- Note `charts.js` has its own private `applyTheme()`; if you ever import `theme.js`'s `applyTheme`, alias it.

## 4. Charts (`charts.js`, shared file)

Chart text, grid and font already follow the theme (they read CSS variables at draw time). The dataset **fill colours** are hard-coded dark
hex values, which are weak on a light background. Fix: read them from the tokens in the existing `applyTheme()`, which runs at the start
of every chart render. Fallback values are the old hex, so a missing token changes nothing.

```diff
   Chart.defaults.font.family = css.getPropertyValue('--font-ui').trim() || 'system-ui, sans-serif';
+  // Dataset colours come from the theme tokens too (the hex values above are only the fallback).
+  const token = (name, fallback) => css.getPropertyValue(name).trim() || fallback;
+  SEVERITY_COLORS.ERROR = token('--error', SEVERITY_COLORS.ERROR);
+  SEVERITY_COLORS.WARNING = token('--warning', SEVERITY_COLORS.WARNING);
+  SEVERITY_COLORS.INFO = token('--info', SEVERITY_COLORS.INFO);
+  for (let i = 0; i < CATEGORY_COLORS.length; i += 1) CATEGORY_COLORS[i] = token(`--chart-${i + 1}`, CATEGORY_COLORS[i]);
 }
```

- No API change: `SEVERITY_COLORS` stays exported with the same shape (nothing outside `charts.js` imports it).
- Dark values equal the old hex exactly, so dark charts are unchanged (verified: the Statistics screenshot is identical).
- Tokens used: `--error`, `--warning`, `--info`, `--chart-1…8` (all defined for both themes).

## 5. Settings integration contract (for the later Settings control)

Nothing is built yet. This is the contract so NEXUS and ATLAS can work in parallel.

| | |
|---|---|
| Placement | top of the Settings dialog body (above "Data source"), as its own labelled group "Theme" |
| Control | three-option segmented choice: **System / Light / Dark**, built on native radio inputs in a `role="radiogroup"` named "Theme" (keyboard: arrow keys; screen readers get the group and selected state for free) |
| Hooks (new, additive) | container `#cfg-theme`; options `#cfg-theme-system`, `#cfg-theme-light`, `#cfg-theme-dark` |
| Initial state | `getThemePreference()` when the dialog opens |
| On change | call `setThemePreference(value)`. It applies instantly, saves, and emits `bla:themechange`. **No Save button involvement:** the existing Save / Save-and-test handlers must not touch the theme |
| Stay in sync | while the dialog is open, `onThemeChange` updates the selection (other tab changed it); unsubscribe when the dialog closes |
| Helper text | one line under the group: "System follows your device setting." |
| Ownership | **ATLAS** builds the presentational control (`js/components/theme-control.js`, returns an element via `h()`, plus its CSS). **NEXUS** inserts one call in `openSettings()`. ATLAS will deliver it on request |
| Suggested e2e | choose Light: `html[data-theme="light"]` and `localStorage["bla.theme"]=="light"`; reload keeps it; choose System with an emulated light OS: light, then flip the OS: follows |

The default stays `dark` until ORACLE decides otherwise; switching to `system` is the one-line change of `DEFAULT_PREFERENCE` in `theme.js`.

## 6. Content-Security-Policy compatibility

Checked against the CSP on `feature/frontend-security` (`script-src 'self'; style-src 'self'; font-src 'self'`, no `unsafe-inline`).

| Part | Why it is compatible |
|---|---|
| `theme-init.js` | external file, not inline, so `script-src 'self'` allows it |
| `theme.js` | only sets `data-*` attributes and a `<meta>` attribute; no `eval`, no inline `style` attribute |
| `@import` of `tokens.css`, `a11y.css`, `fonts.css` | same-origin stylesheets, covered by `style-src 'self'` |
| Inter | same-origin woff2, covered by `font-src 'self'` (no `data:` fonts) |
| `color-mix()` | plain CSS, nothing to allow |

Verified in a real browser under that CSP: 0 violations, 0 console errors, font loaded. Rules to keep it that way: no inline `<script>`, no
`style="…"` attributes or `setAttribute('style', …)` (setting `el.style.x = …` is allowed), no `data:` fonts.

## 7. CSS ownership boundaries

| Area | Owner | Rule |
|---|---|---|
| `web/css/*` (tokens, `style.css`, a11y, fonts, docs) | ATLAS | all colour lives in `tokens.css`; `style.css` only reads tokens |
| `js/theme.js`, `js/theme-init.js`, `web/vendor/fonts/` | ATLAS | keep the two scripts in step (a test enforces it) |
| `js/components/*` (presentational only) | ATLAS | no routing, state or API code |
| `app.js`, `state.js`, `api.js`, `model.js`, page modules | NEXUS | may add class names and ids freely |
| `index.html`, `ui.js`, `charts.js` | shared | changes need ORACLE approval; ATLAS owns only the colour/theme lines in `charts.js` |

Proposed working rules (for ORACLE to confirm):
1. NEXUS needing new styling asks ATLAS, or adds rules to `style.css` that use **tokens only** (no hex, no `rgb()`), marked `/* NEXUS */`; ATLAS reviews.
2. A new colour is a new token in **both** themes. `tokens.test.mjs` fails otherwise, and also fails on any `var(--x)` that is not defined.
3. Keep every existing id, class and `data-*` hook (they are the e2e contract).

## 8. After `feature/frontend-security` merges

- **No textual conflicts.** A scratch merge of this branch into it was clean.
- **One e2e number must change.** The wiring adds a third static `<script>`, and that branch's runner asserts `document.scripts.length == 2`
  in "hostile content created no img/script/iframe/svg elements…". Change `dom["scripts"] == 2` to `== 3` (the real guard against injected
  scripts is the separate `injected == 0` check and is unaffected). That is the only failure the wiring causes.
- **Its CSS adds four rules with literal colours**, which will look slightly off in light. Suggested token versions (tiny hue shift
  in dark, so ORACLE should confirm):

| Rule | Now | Token version |
|---|---|---|
| `.notice-privacy` | `rgba(224,160,48,.12)` | `color-mix(in srgb, var(--warning) 12%, transparent)` |
| `.mode-banner.is-blocked` | `rgba(220,70,70,.18)`, border `.6` | `color-mix(in srgb, var(--error) 18%, transparent)`, border `… 60% …` |
| `.badge-remote` | `rgba(224,160,48,.2)`, border `.7` | `color-mix(in srgb, var(--warning) 20%, transparent)`, border `… 70% …` |
| `.noscript-note` | `color: #fff` | leave: with JavaScript off the page is always dark |

## 9. What was verified (and how)

| Check | Result |
|---|---|
| Wiring on this branch: unit / mock e2e / live e2e | 63/63, 89/89, 110/110 |
| Behaviour rehearsal (13 checks) | default dark; live switch redraws charts in the light colours; switching on another view does not re-render it; saved choice survives reload; `system` follows the OS live including charts; an explicit choice ignores the OS; invalid values rejected; no console errors |
| Default-state screenshots, wired vs unwired | identical (25 of 26 byte-identical; 1 differs by 5 px at delta 1, the usual renderer noise) |
| Scratch merge with `feature/frontend-security`, wired, strict CSP | unit 86/86; its e2e mock 177/177 and live 198/198 **after** the one-number change in section 8 |

## 10. Open items for ORACLE

1. Approve the `index.html` line (section 2).
2. Decide who applies the 14 lines: NEXUS, or ATLAS under ORACLE's authorisation.
3. Confirm the working rules in section 7.
4. Decide when `DEFAULT_PREFERENCE` becomes `system` (after light-theme QA).
