// Theme foundation: preference storage, system resolution, applying, events, and agreement between
// js/theme.js and the pre-paint script js/theme-init.js.  No browser needed: the environment is faked.

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import vm from 'node:vm';

import {
  DEFAULT_PREFERENCE,
  PREFERENCES,
  THEME_CHANGE_EVENT,
  THEME_STORAGE_KEY,
  normalizePreference,
  resolveTheme,
} from '../../js/theme.js';

const INIT_SOURCE = readFileSync(new URL('../../js/theme-init.js', import.meta.url), 'utf8');
let fresh = 0;

function define(name, value) {
  Object.defineProperty(globalThis, name, { value, configurable: true, writable: true });
}

/** Fake browser: storage, matchMedia, window events, <html> and the colour-scheme <meta>. */
function makeEnv({ stored = null, systemLight = false, storageThrows = false, noMatchMedia = false } = {}) {
  const events = new EventTarget();
  const mqlEvents = new EventTarget();
  const store = new Map(stored === null ? [] : [[THEME_STORAGE_KEY, stored]]);
  const env = {
    systemLight,
    store,
    root: { dataset: {}, attrs: {}, setAttribute(k, v) { this.attrs[k] = v; } },
    meta: { content: 'dark', setAttribute(k, v) { if (k === 'content') this.content = v; } },
    emitted: [],
    setSystem(light) {
      env.systemLight = light;
      mqlEvents.dispatchEvent(new Event('change'));
    },
  };
  const storage = {
    getItem(k) { if (storageThrows) throw new Error('blocked'); return store.has(k) ? store.get(k) : null; },
    setItem(k, v) { if (storageThrows) throw new Error('blocked'); store.set(k, String(v)); },
  };
  const mql = {
    get matches() { return env.systemLight; },
    addEventListener: (t, f) => mqlEvents.addEventListener(t, f),
  };
  define('document', {
    documentElement: env.root,
    querySelector: (sel) => (sel === 'meta[name="color-scheme"]' ? env.meta : null),
  });
  define('localStorage', storage);
  define('matchMedia', noMatchMedia ? undefined : () => mql);
  define('addEventListener', (t, f) => events.addEventListener(t, f));
  define('removeEventListener', (t, f) => events.removeEventListener(t, f));
  define('dispatchEvent', (e) => events.dispatchEvent(e));
  events.addEventListener(THEME_CHANGE_EVENT, (e) => env.emitted.push(e.detail));
  env.fireStorage = (key) => { const e = new Event('storage'); e.key = key; events.dispatchEvent(e); };
  return env;
}

function cleanupEnv() {
  for (const k of ['document', 'localStorage', 'matchMedia', 'addEventListener', 'removeEventListener', 'dispatchEvent']) delete globalThis[k];
}

/** A brand-new module instance, so its internal "already initialised" state starts clean. */
async function loadTheme() {
  return import(`../../js/theme.js?fresh=${++fresh}`);
}

// ---- pure logic -------------------------------------------------------------------------------

test('preferences and the shipped default', () => {
  assert.deepEqual([...PREFERENCES], ['system', 'light', 'dark']);
  assert.equal(DEFAULT_PREFERENCE, 'dark', 'the first release keeps the existing dark look by default');
  assert.equal(THEME_STORAGE_KEY, 'bla.theme');
});

test('normalizePreference: anything unknown becomes the default', () => {
  for (const ok of PREFERENCES) assert.equal(normalizePreference(ok), ok);
  for (const bad of [null, undefined, '', 'Dark', 'auto', 'blue', 0, {}, ['dark']]) assert.equal(normalizePreference(bad), DEFAULT_PREFERENCE);
});

test('resolveTheme: explicit choices ignore the OS, system follows it', () => {
  assert.equal(resolveTheme('dark', true), 'dark');
  assert.equal(resolveTheme('light', false), 'light');
  assert.equal(resolveTheme('system', true), 'light');
  assert.equal(resolveTheme('system', false), 'dark');
  assert.equal(resolveTheme('nonsense', true), 'dark', 'invalid input resolves through the default, not the OS');
});

// ---- applying ---------------------------------------------------------------------------------

test('nothing saved: dark, preference is the default, nothing is written to storage', async () => {
  const env = makeEnv({ systemLight: true });
  try {
    const t = await loadTheme();
    assert.deepEqual(t.getThemeState(), { preference: 'dark', theme: 'dark' }, 'a light OS does not change the default');
    t.initTheme();
    assert.equal(env.root.dataset.theme, 'dark');
    assert.equal(env.root.dataset.themePreference, 'dark');
    assert.equal(env.meta.content, 'dark');
    assert.equal(env.store.size, 0, 'merely starting up never saves anything');
  } finally { cleanupEnv(); }
});

test('setThemePreference: persists, applies, updates the colour-scheme meta, and emits once per real change', async () => {
  const env = makeEnv();
  try {
    const t = await loadTheme();
    t.initTheme();
    env.emitted.length = 0;
    assert.deepEqual(t.setThemePreference('light'), { preference: 'light', theme: 'light' });
    assert.equal(env.store.get('bla.theme'), 'light');
    assert.equal(env.root.dataset.theme, 'light');
    assert.equal(env.meta.content, 'light');
    assert.deepEqual(env.emitted, [{ preference: 'light', theme: 'light' }]);
    t.setThemePreference('light');
    assert.equal(env.emitted.length, 1, 'choosing the same thing again is not a change');
    t.setThemePreference('system');
    assert.deepEqual(env.emitted.at(-1), { preference: 'system', theme: 'dark' });
  } finally { cleanupEnv(); }
});

test('setThemePreference rejects unknown values without side effects', async () => {
  const env = makeEnv({ stored: 'light' });
  try {
    const t = await loadTheme();
    t.initTheme();
    env.emitted.length = 0;
    for (const bad of ['auto', '', null, undefined, 'Dark']) assert.equal(t.setThemePreference(bad), null);
    assert.equal(env.store.get('bla.theme'), 'light');
    assert.equal(env.root.dataset.theme, 'light');
    assert.equal(env.emitted.length, 0);
  } finally { cleanupEnv(); }
});

test('a corrupted saved value falls back to the default', async () => {
  const env = makeEnv({ stored: '{"x":1}', systemLight: true });
  try {
    const t = await loadTheme();
    assert.deepEqual(t.initTheme(), { preference: 'dark', theme: 'dark' });
    assert.equal(env.root.dataset.theme, 'dark');
  } finally { cleanupEnv(); }
});

test('blocked storage: still works for the page view, never throws', async () => {
  const env = makeEnv({ storageThrows: true });
  try {
    const t = await loadTheme();
    assert.doesNotThrow(() => t.initTheme());
    assert.equal(env.root.dataset.theme, 'dark');
    assert.doesNotThrow(() => t.setThemePreference('light'));
  } finally { cleanupEnv(); }
});

test('system preference follows the OS live, and only while it is "system"', async () => {
  const env = makeEnv({ stored: 'system', systemLight: false });
  try {
    const t = await loadTheme();
    t.initTheme();
    assert.equal(env.root.dataset.theme, 'dark');
    env.emitted.length = 0;
    env.setSystem(true);
    assert.equal(env.root.dataset.theme, 'light');
    assert.deepEqual(env.emitted, [{ preference: 'system', theme: 'light' }]);
    t.setThemePreference('dark');
    env.emitted.length = 0;
    env.setSystem(false);
    env.setSystem(true);
    assert.equal(env.root.dataset.theme, 'dark', 'an explicit choice ignores the OS');
    assert.equal(env.emitted.length, 0);
  } finally { cleanupEnv(); }
});

test('a change made in another tab is picked up', async () => {
  const env = makeEnv();
  try {
    const t = await loadTheme();
    t.initTheme();
    env.store.set('bla.theme', 'light');
    env.fireStorage('bla.theme');
    assert.equal(env.root.dataset.theme, 'light');
    env.store.set('bla.other', 'x');
    env.emitted.length = 0;
    env.fireStorage('bla.other');
    assert.equal(env.emitted.length, 0, 'unrelated storage keys are ignored');
  } finally { cleanupEnv(); }
});

test('initTheme is idempotent and onThemeChange unsubscribes', async () => {
  const env = makeEnv({ stored: 'system', systemLight: false });
  try {
    const t = await loadTheme();
    t.initTheme();
    t.initTheme();
    const seen = [];
    const off = t.onThemeChange((d) => seen.push(d.theme));
    env.setSystem(true);
    assert.deepEqual(seen, ['light'], 'one listener registered once, not twice');
    off();
    env.setSystem(false);
    assert.deepEqual(seen, ['light']);
  } finally { cleanupEnv(); }
});

test('no matchMedia (old or unusual browser): system resolves to dark, nothing throws', async () => {
  const env = makeEnv({ stored: 'system', noMatchMedia: true });
  try {
    const t = await loadTheme();
    assert.doesNotThrow(() => t.initTheme());
    assert.equal(env.root.dataset.theme, 'dark');
  } finally { cleanupEnv(); }
});

// ---- theme.js and theme-init.js must always agree --------------------------------------------

function runInit({ stored, systemLight, storageThrows, noMatchMedia }) {
  const attrs = {};
  const meta = { content: 'dark', setAttribute(k, v) { if (k === 'content') this.content = v; } };
  const window = {
    localStorage: { getItem() { if (storageThrows) throw new Error('blocked'); return stored; } },
    matchMedia: noMatchMedia ? undefined : () => ({ matches: systemLight }),
  };
  const document = {
    documentElement: { setAttribute(k, v) { attrs[k] = v; } },
    querySelector: () => meta,
  };
  vm.runInNewContext(INIT_SOURCE, { window, document });
  return { theme: attrs['data-theme'], preference: attrs['data-theme-preference'], meta: meta.content };
}

test('pre-paint script and theme.js give identical results for every combination', async () => {
  let combos = 0;
  for (const stored of [null, 'system', 'light', 'dark', 'bogus', 'Dark', '']) {
    for (const systemLight of [false, true]) {
      for (const storageThrows of [false, true]) {
        for (const noMatchMedia of [false, true]) {
          const env = makeEnv({ stored, systemLight, storageThrows, noMatchMedia });
          try {
            const t = await loadTheme();
            const fromModule = t.initTheme();
            const fromScript = runInit({ stored, systemLight, storageThrows, noMatchMedia });
            const label = JSON.stringify({ stored, systemLight, storageThrows, noMatchMedia });
            assert.equal(fromScript.theme, fromModule.theme, `theme differs for ${label}`);
            assert.equal(fromScript.preference, fromModule.preference, `preference differs for ${label}`);
            assert.equal(fromScript.meta, fromModule.theme, `meta differs for ${label}`);
            assert.equal(env.root.dataset.theme, fromModule.theme);
            combos += 1;
          } finally { cleanupEnv(); }
        }
      }
    }
  }
  assert.equal(combos, 56);
});

test('pre-paint script is a small classic script (no import/export, no inline-style writes)', () => {
  assert.ok(!/\b(import|export)\b\s*[{*\w]/.test(INIT_SOURCE.replace(/\/\*[\s\S]*?\*\//g, '')), 'must be loadable without type="module"');
  assert.ok(!/\.style\b|setAttribute\(\s*['"]style/.test(INIT_SOURCE), 'would be blocked by style-src without unsafe-inline');
  assert.ok(INIT_SOURCE.length < 2000, 'keep it tiny: it blocks first paint');
});
