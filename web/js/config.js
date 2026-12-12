// Runtime configuration. Nothing here is backend data.
//
// Precedence for mode / apiBase:
//   1. URL query string:  ?mode=live&api=http://localhost:8000
//   2. localStorage (set from the Settings dialog)
//   3. DEFAULTS below
//
// Default mode is "mock": bundled fixtures that are real backend output
// recorded earlier (see web/dev/make_mock_fixtures.py), clearly labelled MOCK.

export const DEFAULTS = Object.freeze({
  mode: 'mock', // 'mock' | 'live'
  apiBase: '', // '' = same origin as this page (use when the backend serves web/)
});

// Used only until GET /api/health has answered (or when it cannot be reached).
// The real limit is limits.max_upload_bytes from the backend; the backend
// enforces it either way.
export const FALLBACK_MAX_UPLOAD_BYTES = 5_242_880; // 5 MiB

// Extensions we expect for log files. This is only a convenience hint: the
// backend validates file CONTENT, not the name, so an unusual extension never
// blocks an upload (see validateFile in upload.js).
export const COMMON_EXTENSIONS = Object.freeze(['.log', '.txt', '.json', '.jsonl', '.out']);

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
