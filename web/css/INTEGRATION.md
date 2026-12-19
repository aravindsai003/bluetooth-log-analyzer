# Design foundation: integration notes

From ATLAS (UI/UX) to NEXUS (frontend) and ORACLE (review). Token reference and the theme API are in `README.md` in this folder.

## What this branch contains

| Layer | What | Touches NEXUS-owned files? |
|---|---|---|
| Foundation | `tokens.css`, `a11y.css`, `fonts.css` (Inter), `theme.js`, `theme-init.js`, tests | no |
| Polish | `components.css`, `icons.css`, `components/theme-control.js`, a live component kit (`css/kit/`), CSS-only page refinements in `style.css` | no |
| Collision fix | my form-field classes renamed so they cannot restyle the account screens | no |
| Wiring | `index.html` (1 line), `app.js` (7 + 5 lines), `charts.js` (6 lines), `run_e2e.py` (one number) | **yes: reviewed as its own commits** |
| Fixes found on the real auth screens | signed-in header overflow on phones; link hit areas (CSS only) | no |

`auth.css`, `auth.js`, `admin.js`, `session.js` and every account test are **not modified**.

## Theme initialisation

`js/theme-init.js` (classic script, in `<head>` before the stylesheet) sets `html[data-theme]` before first paint. `js/theme.js` then
owns the preference for the life of the page (`system | light | dark` in `localStorage["bla.theme"]`; none saved means **dark**), follows the OS live
while the preference is `system`, syncs other tabs, and emits `bla:themechange`. They agree on every input (a unit test runs both over 56 combinations).
Signing out does not clear the theme: it is a display preference of the browser, not session data. `app.js` redraws only the Statistics view on a theme change.

## CSS ownership (and the one rule that matters)

| Area | Owner |
|---|---|
| `tokens.css`, `a11y.css`, `fonts.css`, `components.css`, `icons.css`, `kit/`, `style.css` | ATLAS |
| `auth.css` (account screens) | NEXUS |
| `app.js`, `state.js`, `api.js`, `session.js`, `auth.js`, `admin.js`, page modules | NEXUS |

**Never reuse a class name the other side already styles.** Two stylesheets defining the same class silently restyles the other's screens and
passes every test. It happened once: my `.field`, `.field-error` and `.auth-links` collided with the account screens (extra spacing, an `"Error:"`
prefix, a spread-out link row). Mine are now `.form-field*` and `.form-links`. To check: list the classes both sides define and see whether either
side's JS uses them. New colours are new tokens in **both** themes (`tokens.test.mjs` enforces parity and rejects undefined `var(--x)`).

## Content-Security-Policy

Compatible with `script-src 'self'; style-src 'self'; font-src 'self'`: the pre-paint script is an external file; `theme.js` only sets `data-*`
attributes; stylesheets are same-origin `@import`s; Inter is a same-origin woff2. Keep it that way: no inline `<script>`, no `style="..."` attributes or
`setAttribute('style', ...)` (setting `el.style.x = ...` is fine), no `data:` fonts.

## Settings control contract

`openSettings()` shows a "Theme" radio group (`#cfg-theme`, options `#cfg-theme-system|light|dark`) above "Data source". It calls
`setThemePreference()` on change, so it applies and saves instantly and is **not** part of Save. It follows changes made elsewhere while the dialog is open
and releases its `onThemeChange` subscription when the dialog closes (verified: 3 opens, 3 releases).

## Verifying

```sh
node --test web/tests/unit/*.test.mjs
python3 web/tests/e2e/run_e2e.py --skip-live          # mock + security + a11y groups
BTLA_AUTH_REPO=$PWD python3 web/tests/e2e/run_e2e.py   # includes the real-backend LIVE-AUTH group
```

## Known limitations

- The signed-in header is four rows tall on a 390px phone. Tidying it needs a DOM change (reordering interactive items with CSS would put
  focus order out of step with visual order), so it is left to NEXUS.
- The Redact checkbox is 18px: compliant with WCAG 2.5.8 through its spacing exception (no other target within 24px) rather than by size.
- The default theme is still **dark**. Switching the default to `system` is one line (`DEFAULT_PREFERENCE` in `theme.js`) after light-theme QA.
- The wrong-credentials message ends in a technical suffix (`HTTP 401 · invalid_credentials`). That is NEXUS's copy.
