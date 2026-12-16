// Theme foundation: dark / light / system.  Owner: ATLAS.  Integration contract: web/css/README.md ("Theme contract").
//
// What this module does, and all it does:
//   - keeps ONE user preference, 'system' | 'light' | 'dark', in localStorage under 'bla.theme'
//   - resolves it to a concrete theme ('dark' | 'light'; 'system' follows the OS, live)
//   - writes the result to <html data-theme="..." data-theme-preference="...">, which css/tokens.css reads
//   - announces changes with a 'bla:themechange' event on window
// It does not draw any UI, touch routing or application state, or talk to the backend.
//
// Until the Settings UI offers a choice, the default is 'dark': the shipped appearance.  Changing
// DEFAULT_PREFERENCE to 'system' is the one-line switch to follow the OS by default (planned after light-theme QA).
//
// Content-Security-Policy safe: no inline styles or scripts; it only sets data-* attributes.

export const THEME_STORAGE_KEY = 'bla.theme';
export const THEME_CHANGE_EVENT = 'bla:themechange';
export const PREFERENCES = Object.freeze(['system', 'light', 'dark']);
export const DEFAULT_PREFERENCE = 'dark';

const LIGHT_QUERY = '(prefers-color-scheme: light)';

// ---- Pure logic (no DOM; unit-tested) ---------------------------------------------------------

/** Any unknown value (missing, corrupted, from an older version) becomes the default. */
export function normalizePreference(value) {
  return PREFERENCES.includes(value) ? value : DEFAULT_PREFERENCE;
}

/** The concrete theme for a preference. `systemPrefersLight` only matters for 'system'. */
export function resolveTheme(preference, systemPrefersLight = false) {
  const pref = normalizePreference(preference);
  if (pref === 'system') return systemPrefersLight ? 'light' : 'dark';
  return pref;
}

// ---- Environment access (always guarded: storage may be blocked, matchMedia may be missing) -----

function storageGet() {
  try {
    return globalThis.localStorage ? globalThis.localStorage.getItem(THEME_STORAGE_KEY) : null;
  } catch {
    return null;
  }
}

function storageSet(value) {
  try {
    if (globalThis.localStorage) globalThis.localStorage.setItem(THEME_STORAGE_KEY, value);
    return true;
  } catch {
    return false; // private mode etc.: the choice applies for this page view but will not persist
  }
}

function lightQuery() {
  try {
    return typeof globalThis.matchMedia === 'function' ? globalThis.matchMedia(LIGHT_QUERY) : null;
  } catch {
    return null;
  }
}

export function systemPrefersLight() {
  return Boolean(lightQuery()?.matches);
}

// ---- Public API ---------------------------------------------------------------------------------

/** The saved preference: 'system' | 'light' | 'dark'. DEFAULT_PREFERENCE when nothing valid is saved. */
export function getThemePreference() {
  return normalizePreference(storageGet());
}

/** The concrete theme right now: 'dark' | 'light'. */
export function getResolvedTheme() {
  return resolveTheme(getThemePreference(), systemPrefersLight());
}

/** { preference, theme } as currently applied to the page. */
export function getThemeState() {
  const preference = getThemePreference();
  return { preference, theme: resolveTheme(preference, systemPrefersLight()) };
}

let applied = null; // last { preference, theme } written to the page, to emit the event only on real changes

/**
 * Write the current preference to the page (data-theme, data-theme-preference, <meta name="color-scheme">).
 * Emits 'bla:themechange' when the preference or resulting theme differs from what was applied before.
 * Safe to call any number of times.
 */
export function applyTheme() {
  const state = getThemeState();
  const root = globalThis.document?.documentElement;
  if (root) {
    root.dataset.theme = state.theme;
    root.dataset.themePreference = state.preference;
    globalThis.document.querySelector('meta[name="color-scheme"]')?.setAttribute('content', state.theme);
  }
  const changed = !applied || applied.preference !== state.preference || applied.theme !== state.theme;
  applied = state;
  if (changed && typeof globalThis.dispatchEvent === 'function' && typeof globalThis.CustomEvent === 'function') {
    globalThis.dispatchEvent(new globalThis.CustomEvent(THEME_CHANGE_EVENT, { detail: { ...state } }));
  }
  return state;
}

/**
 * Choose a preference ('system' | 'light' | 'dark'), save it and apply it at once.
 * Returns the new { preference, theme }, or null when `preference` is not one of the three (nothing changes).
 */
export function setThemePreference(preference) {
  if (!PREFERENCES.includes(preference)) return null;
  storageSet(preference);
  return applyTheme();
}

let initialised = false;

/**
 * Call once at start-up (before the first render).  Applies the saved preference, then keeps the page in step with
 *   - the operating system's light/dark setting (only has an effect while the preference is 'system'), and
 *   - changes made in another tab (the 'storage' event).
 * Idempotent.  Returns the applied { preference, theme }.
 */
export function initTheme() {
  const state = applyTheme();
  if (initialised) return state;
  initialised = true;

  const query = lightQuery();
  if (query) {
    const onSystemChange = () => {
      if (getThemePreference() === 'system') applyTheme();
    };
    if (typeof query.addEventListener === 'function') query.addEventListener('change', onSystemChange);
    else if (typeof query.addListener === 'function') query.addListener(onSystemChange); // older Safari
  }
  if (typeof globalThis.addEventListener === 'function') {
    globalThis.addEventListener('storage', (event) => {
      if (event.key === THEME_STORAGE_KEY || event.key === null) applyTheme();
    });
  }
  return state;
}

/** Subscribe to theme changes. `listener({ preference, theme })`. Returns the unsubscribe function. */
export function onThemeChange(listener) {
  const handler = (event) => listener(event.detail);
  globalThis.addEventListener?.(THEME_CHANGE_EVENT, handler);
  return () => globalThis.removeEventListener?.(THEME_CHANGE_EVENT, handler);
}

/** The computed value of a design token, e.g. themeToken('--error').  For canvas code (Chart.js) that cannot use CSS. */
export function themeToken(name) {
  const root = globalThis.document?.documentElement;
  if (!root || typeof globalThis.getComputedStyle !== 'function') return '';
  return globalThis.getComputedStyle(root).getPropertyValue(name).trim();
}
