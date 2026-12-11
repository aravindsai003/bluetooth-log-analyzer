// Runtime configuration. Nothing here is backend data.
//
// Precedence for mode / apiBase:
//   1. URL query string:  ?mode=live&api=http://localhost:8000
//   2. localStorage (set from the Settings dialog)
//   3. DEFAULTS below
//
// Default mode is "mock" until Account 1 confirms the API contract.

export const DEFAULTS = Object.freeze({
  mode: 'mock', // 'mock' | 'live'
  apiBase: '', // '' = same origin as this page (use when the backend serves web/)
});

// Client-side upload checks. The backend limit is NOT confirmed yet; these are
// conservative placeholders and must be aligned with Account 1.
export const LIMITS = Object.freeze({
  maxBytes: 10 * 1024 * 1024,
  extensions: ['.log', '.txt', '.json', '.jsonl', '.out'],
});

export const TIMEOUTS_MS = Object.freeze({
  health: 8000,
  results: 20000,
  report: 20000,
  analyze: 120000,
});

const KEY_MODE = 'bla.mode';
const KEY_BASE = 'bla.apiBase';

function storageGet(key) {
  try {
    return globalThis.localStorage ? globalThis.localStorage.getItem(key) : null;
  } catch {
    return null;
  }
}

function storageSet(key, value) {
  try {
    if (globalThis.localStorage) globalThis.localStorage.setItem(key, value);
  } catch {
    /* storage unavailable (private mode etc.): setting just won't persist */
  }
}

export function getConfig() {
  const params = new URLSearchParams(globalThis.location?.search ?? '');
  const modeParam = params.get('mode');
  const apiParam = params.get('api');
  const storedMode = storageGet(KEY_MODE);
  const storedBase = storageGet(KEY_BASE);

  const rawMode = modeParam ?? storedMode ?? DEFAULTS.mode;
  const mode = rawMode === 'live' ? 'live' : 'mock';
  const apiBase = (apiParam ?? storedBase ?? DEFAULTS.apiBase).trim();
  return { mode, apiBase };
}

export function setConfig({ mode, apiBase }) {
  if (mode) storageSet(KEY_MODE, mode === 'live' ? 'live' : 'mock');
  if (typeof apiBase === 'string') storageSet(KEY_BASE, apiBase.trim());
}
