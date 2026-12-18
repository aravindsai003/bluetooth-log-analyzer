// Design-token guard.  Reads css/tokens.css (not a copy of its values) and checks, for BOTH themes:
//   - WCAG 2.1 AA contrast of every text/background pairing the stylesheet actually uses (4.5:1 text, 3:1 non-text)
//   - the light theme overrides every colour token the dark theme defines (no half-themed token)
//   - every var(--token) used by the stylesheets is defined
// Failing here means a token edit made something unreadable, or a token was added to one theme only.

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

const read = (name) => readFileSync(new URL(`../../css/${name}`, import.meta.url), 'utf8');
const stripComments = (css) => css.replace(/\/\*[\s\S]*?\*\//g, '');

// ---- parse tokens.css --------------------------------------------------------------------------
function blocks(css) {
  const out = [];
  for (const m of stripComments(css).matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    const decls = new Map();
    for (const part of m[2].split(';')) {
      const i = part.indexOf(':');
      if (i > 0) decls.set(part.slice(0, i).trim(), part.slice(i + 1).trim());
    }
    out.push({ selector: m[1].trim(), decls });
  }
  return out;
}
const tokensCss = read('tokens.css');
const all = blocks(tokensCss);
const base = new Map();
for (const b of all.filter((x) => x.selector === ':root')) for (const [k, v] of b.decls) base.set(k, v);
const lightOnly = all.find((x) => x.selector === ':root[data-theme="light"]').decls;
const THEMES = { dark: base, light: new Map([...base, ...lightOnly]) };

// ---- colour maths (WCAG 2.1 relative luminance) -----------------------------------------------
function resolve(theme, value, depth = 0) {
  assert.ok(depth < 8, `token reference loop at ${value}`);
  const ref = /^var\((--[\w-]+)\)$/.exec(value);
  if (ref) { assert.ok(THEMES[theme].has(ref[1]), `${ref[1]} undefined in ${theme}`); return resolve(theme, THEMES[theme].get(ref[1]), depth + 1); }
  let m = /^#([0-9a-f]{6})$/i.exec(value);
  if (m) return { rgb: [0, 2, 4].map((i) => parseInt(m[1].slice(i, i + 2), 16)), a: 1 };
  m = /^rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*(?:,\s*([\d.]+))?\s*\)$/.exec(value);
  if (m) return { rgb: [+m[1], +m[2], +m[3]], a: m[4] === undefined ? 1 : +m[4] };
  throw new Error(`cannot parse colour: ${value}`);
}
const colour = (theme, name) => resolve(theme, THEMES[theme].get(name) ?? assert.fail(`${name} missing in ${theme}`));
const over = (fg, bg) => fg.rgb.map((v, i) => v * fg.a + bg.rgb[i] * (1 - fg.a));
const lin = (c) => ((c /= 255) <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
const lum = (rgb) => 0.2126 * lin(rgb[0]) + 0.7152 * lin(rgb[1]) + 0.0722 * lin(rgb[2]);
const ratio = (a, b) => (Math.max(lum(a), lum(b)) + 0.05) / (Math.min(lum(a), lum(b)) + 0.05);

/** A pairing side: a token name, or a status tint as the stylesheet builds it: color-mix(token pct%, transparent) over a surface. */
function side(theme, spec) {
  if (typeof spec === 'string') return colour(theme, `--${spec}`).rgb;
  const bg = colour(theme, `--${spec.over}`);
  const tint = colour(theme, `--${spec.tint}`);
  return over({ rgb: tint.rgb, a: spec.pct / 100 }, bg);
}
const tint = (token, pct, onto) => ({ tint: token, pct, over: onto });

// Every pairing below is one the stylesheet really produces (see style.css rules named in the comments).
const SURFACES = ['bg', 'surface', 'surface-2', 'surface-3'];
const TEXT_PAIRS = [
  ...SURFACES.map((s) => [`--text on --${s}`, 'text', s]),
  ...[...SURFACES, 'input-bg'].map((s) => [`--text-dim on --${s}`, 'text-dim', s]),
  ...['bg', 'surface', 'surface-2'].map((s) => [`--accent (links, active nav) on --${s}`, 'accent', s]),
  ['--accent-contrast on --accent (primary button)', 'accent-contrast', 'accent'],
  ['--on-error on --error (danger button)', 'on-error', 'error'],
  ['--mock-text on --mock-bg (banner, note)', 'mock-text', 'mock-bg'],
  ['--mock-link on --mock-bg (banner link, MOCK badge)', 'mock-link', 'mock-bg'],
];
for (const status of ['error', 'warning', 'info', 'ok']) {
  for (const s of ['bg', 'surface']) {
    TEXT_PAIRS.push([`--${status} text on --${s}`, status, s]);
    TEXT_PAIRS.push([`--${status} text on its 15% tint over --${s} (severity badge)`, status, tint(status, 15, s)]);
    TEXT_PAIRS.push([`--text on ${status} 20% tint over --${s} (selected filter chip)`, 'text', tint(status, 20, s)]);
    TEXT_PAIRS.push([`--text on ${status} 10% tint over --${s} (notice)`, 'text', tint(status, 10, s)]);
    TEXT_PAIRS.push([`--text on ${status} 6% tint over --${s} (state box)`, 'text', tint(status, 6, s)]);
  }
}
for (const s of ['bg', 'surface']) {
  TEXT_PAIRS.push([`--ok on its 12% tint over --${s} (LIVE badge)`, 'ok', tint('ok', 12, s)]);
  TEXT_PAIRS.push([`--ok on its 10% tint over --${s} (MACs masked badge)`, 'ok', tint('ok', 10, s)]);
  TEXT_PAIRS.push([`--warning on its 12% tint over --${s} (MACs NOT masked badge)`, 'warning', tint('warning', 12, s)]);
  TEXT_PAIRS.push([`--text on accent 10% tint over --${s} (info notice)`, 'text', tint('accent', 10, s)]);
}

const NON_TEXT_PAIRS = [
  ['focus ring (--focus-ring) on --bg', 'focus-ring', 'bg', 3],
  ['focus ring (--focus-ring) on --surface', 'focus-ring', 'surface', 3],
  ['focus ring (--focus-ring) on --surface-2', 'focus-ring', 'surface-2', 3],
];
const CONTROL_BORDER_PAIRS = [
  ['form-control border on --input-bg', 'border-control', 'input-bg', 3],
  ['form-control border on --surface', 'border-control', 'surface', 3],
];
// Known gaps: none. (The dark form-control border gap, 1.3-1.4:1 in the original baseline, was closed by --border-control #5f6b7c.)
// Add an entry here, 'theme|label', only to record a deliberate, documented exception; it is reported, never silently ignored.
const KNOWN_GAPS = new Set();

for (const theme of Object.keys(THEMES)) {
  test(`[${theme}] text contrast meets WCAG AA (4.5:1) for every pairing the stylesheet uses`, () => {
    const failures = [];
    for (const [label, fg, bg] of TEXT_PAIRS) {
      const r = ratio(side(theme, fg), side(theme, bg));
      if (r < 4.5) failures.push(`${label}: ${r.toFixed(2)}`);
    }
    assert.deepEqual(failures, [], `${theme}: below 4.5:1`);
  });

  test(`[${theme}] non-text contrast (focus ring, control borders) meets WCAG 1.4.11 (3:1)`, (t) => {
    const failures = [];
    for (const [label, fg, bg, min] of [...NON_TEXT_PAIRS, ...CONTROL_BORDER_PAIRS]) {
      const r = ratio(side(theme, fg), side(theme, bg));
      if (r >= min) continue;
      if (KNOWN_GAPS.has(`${theme}|${label}`)) t.diagnostic(`KNOWN BASELINE GAP (${theme}): ${label} is ${r.toFixed(2)}:1, needs ${min}:1`);
      else failures.push(`${label}: ${r.toFixed(2)}`);
    }
    assert.deepEqual(failures, [], `${theme}: below minimum`);
  });
}

test('--text-faint is documented as non-essential: it must still be visible (>= 3:1) on --surface in both themes', () => {
  for (const theme of Object.keys(THEMES)) assert.ok(ratio(side(theme, 'text-faint'), side(theme, 'surface')) >= 3, theme);
});

// ---- structure ---------------------------------------------------------------------------------
test('the light theme overrides every colour token the dark theme defines', () => {
  const isColour = (v) => /^(#|rgba?\()/.test(v);
  const colourTokens = [...base].filter(([, v]) => isColour(v)).map(([k]) => k);
  assert.ok(colourTokens.length >= 30, `expected a full colour set, found ${colourTokens.length}`); // 34 literal colours today
  const missing = colourTokens.filter((k) => !lightOnly.has(k));
  assert.deepEqual(missing, [], 'colour tokens with no light value');
  // Derived colour tokens (var(...) aliases such as --input-bg: var(--bg)) must be re-stated in light too when their source differs.
  for (const k of ['--input-bg', '--border-control', '--focus-ring']) assert.ok(lightOnly.has(k), `${k} must be set for light`);
});

test('every var(--token) used by the stylesheets is defined in tokens.css', () => {
  const defined = new Set(base.keys());
  const undefinedRefs = [];
  for (const file of ['style.css', 'a11y.css', 'fonts.css', 'icons.css', 'components.css', 'kit/kit.css']) {
    const css = stripComments(read(file));
    // A file may also declare private custom properties for itself (icons.css sets --icon per selector).
    const local = new Set([...css.matchAll(/(--[\w-]+)\s*:/g)].map((m) => m[1]));
    for (const m of css.matchAll(/var\(\s*(--[\w-]+)\s*(,[^)]*)?\)/g)) {
      if (!defined.has(m[1]) && !local.has(m[1]) && !m[2]) undefinedRefs.push(`${file}: ${m[1]}`);
    }
  }
  assert.deepEqual([...new Set(undefinedRefs)], []);
});

test('dark theme values are the original shipped values plus the one documented a11y change (baseline must not drift silently)', () => {
  const expected = {
    '--bg': '#0f131a', '--surface': '#171c26', '--surface-2': '#1e2531', '--border': '#2a3140', '--text': '#e6e9ef',
    '--text-dim': '#9aa4b2', '--accent': '#5b9cf5', '--accent-contrast': '#08111f', '--error': '#ef6b6b',
    '--warning': '#f2b84b', '--info': '#6aa9f4', '--ok': '#4fd18b', '--radius': 'var(--radius-lg)', '--sidebar-w': '224px',
    '--border-control': '#5f6b7c', // the one deliberate change to the baseline palette: a11y fix, see README
    '--radius-lg': '8px',
  };
  for (const [k, v] of Object.entries(expected)) assert.equal(base.get(k), v, `${k} changed`);
  // The font stack is the original system stack, with only the vendored family added in front.
  assert.match(base.get('--font-ui'), /^"BTLA Inter", system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif$/);
  assert.equal(base.get('--font-mono'), 'ui-monospace, SFMono-Regular, Menlo, Consolas, "Liberation Mono", monospace');
});

test('no colour is chosen by prefers-color-scheme in CSS: the theme has exactly one decider (theme.js)', () => {
  for (const file of ['tokens.css', 'style.css', 'a11y.css']) {
    assert.ok(!/prefers-color-scheme/.test(stripComments(read(file))), `${file} must not branch on prefers-color-scheme`);
  }
});
