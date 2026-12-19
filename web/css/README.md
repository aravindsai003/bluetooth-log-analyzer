# BTLA design foundation (`web/css`)

Owner: ATLAS (UI/UX). Scope of this layer: tokens, typography, themes, focus and contrast. It does **not** restyle
individual pages; every existing class, id, `data-*` attribute and JavaScript hook is unchanged.

## Files

| File | Role | Loaded |
|---|---|---|
| `tokens.css` | Every design token: colour per theme, spacing, type, radius, motion, stacking, font stacks | `@import` from `style.css` |
| `a11y.css` | Additive accessibility rules (non-colour state cue, dropzone focus, forced-colours) | `@import` from `style.css` |
| `fonts.css` | `@font-face` for self-hosted Inter | `@import` from `style.css` |
| `style.css` | Layout and component rules. Reads tokens only; defines no colour | `index.html` (unchanged) |

`index.html` still links only `css/style.css`; the other files arrive through `@import`, so no shared file changed.

## Tokens

The dark theme is `:root` and holds the **original shipped values, unchanged**. The light theme is
`:root[data-theme="light"]` and overrides every colour token. There is no `prefers-color-scheme` media query in CSS: the
theme is decided in exactly one place, `js/theme.js` (and its pre-paint twin `js/theme-init.js`).

### Colour (dark / light)

| Token | Dark | Light | Use |
|---|---|---|---|
| `--bg` | `#0f131a` | `#f7f8fa` | page background |
| `--surface` | `#171c26` | `#ffffff` | panels, sidebar, topbar |
| `--surface-2` | `#1e2531` | `#f1f3f6` | controls, table head, inset blocks |
| `--surface-3` | `#262e3d` | `#e7ebf0` | hover / active fill (new, available) |
| `--input-bg` | `var(--bg)` | `#ffffff` | text inputs |
| `--border` | `#2a3140` | `#dde2e9` | default 1px line |
| `--border-subtle` | `#212836` | `#eceff3` | hairlines inside tables/lists (new, available) |
| `--border-strong` | `#3a4252` | `#c3cbd6` | emphasis outlines (new, available) |
| `--border-control` | `#5f6b7c` | `#7d8796` | form-control border (`.input`); 3:1 or better in both themes |
| `--text` | `#e6e9ef` | `#12161c` | primary text |
| `--text-dim` | `#9aa4b2` | `#4a5565` | secondary text, AA on every surface |
| `--text-faint` | `#6f7a8a` | `#7b8696` | decoration only. **Never essential text** |
| `--accent` | `#5b9cf5` | `#2457c5` | primary action, links, active nav, focus |
| `--accent-hover` | `#7ab0f8` | `#1b47a6` | (new, available) |
| `--accent-contrast` | `#08111f` | `#ffffff` | text on `--accent` |
| `--accent-2` | `#8b6cf0` | `#6d4fd9` | logo gradient only |
| `--focus-ring` | `var(--accent)` | `var(--accent)` | keyboard focus outline |
| `--error` `--warning` `--info` `--ok` | `#ef6b6b` `#f2b84b` `#6aa9f4` `#4fd18b` | `#b3261e` `#8a5300` `#1b5fb8` `#127040` | status text/fill |
| `--issue` | `#b48ef5` | `#6a3dc4` | "detected issues" tone |
| `--on-error` | `#1a0d0d` | `#ffffff` | text on solid `--error` |
| `--mock-bg/-border/-text/-link` | `#3a2f12 #6b5420 #f7dfa6 #ffd77a` | `#fff4d6 #e0bb62 #5c3f00 #7a4f00` | the amber MOCK treatment |
| `--row-hover` `--overlay` `--shadow-sidebar` `--shadow-pop` | see file | see file | interaction and elevation |
| `--chart-1…8` | see file | see file | categorical chart palette |

**Status tints are derived, not stored:** `color-mix(in srgb, var(--error) 15%, transparent)`. Recipes in use:
badge background 12-15%, notice 10%, state box 6%, selected chip 20%, border 35-55%. A new status colour needs no new tint tokens.

### Scales (theme independent)

| Group | Tokens |
|---|---|
| Spacing (4px grid) | `--space-1…8` = 4, 8, 12, 16, 20, 24, 32, 48 px |
| Radius | `--radius-sm` 4, `--radius-md` 6, `--radius-lg` 8, `--radius-xl` 12, `--radius-full` 999; legacy `--radius` = `--radius-lg` |
| Type (px) | `--text-xs` 12, `-sm` 13, `-base` 15, `-md` 16, `-lg` 20, `-xl` 24, `-2xl` 28; `--leading-tight` 1.25, `--leading-base` 1.5; weights 400 / 500 / 600 |
| Motion | `--duration-fast` 120ms, `--duration-base` 180ms, `--ease-standard` |
| Stacking | `--z-topbar` 10, `--z-sidebar` 30, `--z-toast` 60, `--z-skip` 100 |
| Layout | `--sidebar-w` 224px |

Tokens marked *new, available* exist for the next phases and are not yet consumed. The base text size stays 15px;
moving to 14px is a visible change deferred to the palette/type refresh.

## Fonts

Strategy: **Inter** (UI) + **system monospace** (log text, ids). Monospace is deliberately not vendored.

| | |
|---|---|
| Font | Inter 4.001, variable weight axis 100-900, Latin subset |
| File | `vendor/fonts/inter-latin-wght-normal.woff2`, **48,368 bytes** (47 KB), unmodified |
| Source | npm `@fontsource-variable/inter@5.3.2` |
| SHA-256 | `7607354f1c7c3affaa83d5efbc70b35528d5f4a9d2976f5537c21a5ffc9caa90` |
| Licence | SIL Open Font License 1.1: bundling and redistribution permitted; the copyright notice and licence text must accompany the font |
| Family name | `"BTLA Inter"` (cannot be satisfied by a different locally installed Inter) |
| Fallback | the previous system stack, unchanged; non-Latin characters also fall through to it (`unicode-range`) |

**Status: enabled.** `fonts.css` is imported by `style.css` and the file and licence are in `vendor/fonts/` (`LICENSE-Inter.txt` is the
OFL text from the npm package; the SHA-256 above was checked on the committed file). If the font ever has to be re-vendored:

```sh
npm pack @fontsource-variable/inter@5.3.2 && tar xzf fontsource-variable-inter-5.3.2.tgz
cp package/files/inter-latin-wght-normal.woff2 web/vendor/fonts/
cp package/LICENSE web/vendor/fonts/LICENSE-Inter.txt
sha256sum web/vendor/fonts/inter-latin-wght-normal.woff2   # must equal the SHA-256 above
```

To switch Inter off without touching anything else, comment out the `@import url("fonts.css");` line in `style.css`: `--font-ui`
then resolves to the previous system stack. Verified under the strict CSP of `feature/frontend-security` (`font-src 'self'`, no
inline): no violations, the font loads, and the mock e2e passes.

## Theme contract (for NEXUS)

Exact wiring diffs, the Settings-control contract, CSP notes and ownership rules are in [`INTEGRATION.md`](INTEGRATION.md).

`html[data-theme]` is `dark` or `light`. `html[data-theme-preference]` is `system`, `light` or `dark`. The preference is
stored in `localStorage` key **`bla.theme`**. No value saved, or an invalid one, means **`dark`**
(`DEFAULT_PREFERENCE` in `theme.js`; the one-line switch to `system` once light-theme QA is signed off).

`js/theme.js` (ES module) exports:

| Export | Purpose |
|---|---|
| `initTheme()` | call once at start-up, before the first render. Applies the saved preference, then follows OS changes (only while `system`) and other tabs. Idempotent |
| `setThemePreference(pref)` | `'system' \| 'light' \| 'dark'`. Saves, applies, emits the event. Returns `{preference, theme}`, or `null` for an invalid value |
| `getThemeState()` / `getThemePreference()` / `getResolvedTheme()` | read current state |
| `onThemeChange(fn)` | `fn({preference, theme})`; returns an unsubscribe function |
| `themeToken('--error')` | computed token value, for canvas code |
| `THEME_CHANGE_EVENT` = `'bla:themechange'` | `CustomEvent` on `window`, `detail: {preference, theme}`, emitted only on a real change |

**Wiring (done on this branch; it touches NEXUS-owned files, so it is its own commit):**

1. `index.html`: `<script src="js/theme-init.js"></script>` in `<head>`, before the first stylesheet. A plain blocking script (not
   `module`, `defer` or `async`); external, so it is allowed by `script-src 'self'`. It sets `data-theme` before first paint, so there is no flash.
2. `app.js`: imports `initTheme`, `onThemeChange`; `initTheme()` is the first statement of `boot()`; a theme change redraws the Statistics view
   only (charts paint into a canvas; every other view follows CSS variables by itself).
3. `charts.js`: dataset colours read `--error`, `--warning`, `--info`, `--chart-1…8` inside the existing `applyTheme()`. The old hex values are the fallback.
4. `run_e2e.py`: the static script count 2 -> 3 (chart library, theme-init, app). The real injection guard, `injected == 0`, is unchanged.
5. Settings: `openSettings()` shows a Theme control (`js/components/theme-control.js`): System / Light / Dark radios, applies instantly, not part of Save.

Do not set `data-theme` anywhere else, do not branch on `prefers-color-scheme` in CSS, and do not store theme state in `state.js`.
`web/tests/unit/theme.test.mjs` fails if `theme.js` and `theme-init.js` ever disagree.

## Accessibility

- Contrast: `web/tests/unit/tokens.test.mjs` reads `tokens.css` and asserts WCAG 2.1 AA (4.5:1 text, 3:1 non-text) for every
  pairing the stylesheet produces, including text on status tints, in **both** themes.
- Focus: one global `:focus-visible` 2px accent outline with 2px offset. The dropzone (focus lands on a hidden file input) now
  shows it too (`a11y.css`).
- Not colour alone: severity badges carry text; a toggled severity chip now also shows a check mark; the active nav item has a bar
  and `aria-current`; forced-colours mode keeps borders/outlines.
- Disabled controls keep their existing reduced-opacity, `not-allowed` treatment (exempt from contrast rules).
- **Form-control borders (WCAG 1.4.11, 3:1):** measured on every real `.input` in the app (search, category and sort selects, the two
  Settings fields). Dark: 3.44:1 against the input fill and 3.15-3.44:1 against the surface behind it (worst case: the Settings dialog).
  Light: 3.42-3.63:1. The original dark border (`--border`, 1.3-1.4:1) was the only known gap; `--border-control: #5f6b7c` closes it, and
  it is the single deliberate change to the original dark palette. Buttons and chips are identified by their text, so their borders are
  not subject to the 3:1 rule and are unchanged.

## Changing tokens

Edit `tokens.css` only. Add a colour to **both** themes (a test enforces parity). Run
`node --test web/tests/unit/*.test.mjs`. The dark values are pinned by a test so they cannot drift silently; changing the dark
palette on purpose means updating that test in the same commit.
