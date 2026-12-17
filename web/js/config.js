// Runtime configuration. Nothing here is backend data.
//
// Precedence for mode / apiBase:
//   1. URL query string:  ?mode=live&api=http://localhost:8000
//   2. localStorage (set from the Settings dialog)
//   3. DEFAULTS below
//
// The API base decides where uploaded logs are sent, so it is checked by
// parseApiBase() below and never used silently when it is unexpected:
//   - empty = the page's own origin; loopback (localhost, 127.x, ::1) is fine;
//   - plain http:// to any other host is refused (logs would travel unencrypted);
//   - an https:// host that is not this machine is used only after the user has
//     approved that exact origin in Settings. A link (?api=) cannot add one.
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
  analyze: 330000, // must stay above the backend's total upload limit (300 s) so its 408 arrives before this page gives up
});

const KEY_MODE = 'bla.mode';
const KEY_BASE = 'bla.apiBase';
const KEY_APPROVED = 'bla.apiApproved'; // the one non-local origin the user approved in Settings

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

function storageRemove(key) {
  try {
    globalThis.localStorage?.removeItem(key);
  } catch {
    /* ignore */
  }
}

function isLoopbackHost(hostname) {
  // IPv6 ::1 is deliberately not listed: the page's Content-Security-Policy (index.html) cannot name it.
  const host = hostname.toLowerCase();
  return host === 'localhost' || host.endsWith('.localhost') || /^127(\.\d{1,3}){3}$/.test(host);
}

/**
 * Check an API base URL typed by the user or given in a link.
 * @param {string} raw
 * @param {string} pageOrigin  origin of this page, e.g. "http://127.0.0.1:8000"
 * @returns {{ok: true, base: string, origin: string, kind: 'same-origin'|'local'|'remote'}
 *         | {ok: false, code: string, message: string}}
 */
export function parseApiBase(raw, pageOrigin = '') {
  const text = String(raw ?? '').trim();
  if (!text) return { ok: true, base: '', origin: pageOrigin, kind: 'same-origin' };
  let url;
  try {
    url = new URL(text);
  } catch {
    return { ok: false, code: 'invalid_url', message: 'The API address is not a valid URL. Use something like http://127.0.0.1:8000.' };
  }
  if (url.protocol !== 'http:' && url.protocol !== 'https:') {
    return { ok: false, code: 'invalid_scheme', message: 'The API address must start with http:// or https://.' };
  }
  if (url.username || url.password) {
    return { ok: false, code: 'credentials_in_url', message: 'The API address must not contain a user name or password.' };
  }
  if (url.search || url.hash) {
    return { ok: false, code: 'invalid_url', message: 'The API address must not contain a query string or a # fragment.' };
  }
  const base = `${url.origin}${url.pathname.replace(/\/+$/, '')}`;
  if (url.origin === pageOrigin) return { ok: true, base, origin: url.origin, kind: 'same-origin' };
  if (isLoopbackHost(url.hostname)) return { ok: true, base, origin: url.origin, kind: 'local' };
  if (url.protocol === 'http:') {
    return {
      ok: false,
      code: 'insecure_remote',
      message: `Refusing ${url.origin}: your logs would be sent over unencrypted HTTP to another computer. Use https://, or a backend on this computer.`,
    };
  }
  return { ok: true, base, origin: url.origin, kind: 'remote' };
}

/**
 * Current configuration.
 * `apiIssue` is null, or {code, message} when the configured API address must
 * not be used; api.js then refuses to send anything instead of guessing.
 */
export function getConfig() {
  const params = new URLSearchParams(globalThis.location?.search ?? '');
  const modeParam = params.get('mode');
  const apiParam = params.get('api');
  const storedMode = storageGet(KEY_MODE);
  const storedBase = storageGet(KEY_BASE);

  const rawMode = modeParam ?? storedMode ?? DEFAULTS.mode;
  const mode = rawMode === 'live' ? 'live' : 'mock';
  const fromLink = apiParam !== null;
  const rawBase = (apiParam ?? storedBase ?? DEFAULTS.apiBase).trim();

  const parsed = parseApiBase(rawBase, globalThis.location?.origin ?? '');
  let apiIssue = null;
  let apiKind = 'same-origin';
  if (!parsed.ok) {
    apiIssue = { code: parsed.code, message: parsed.message };
  } else {
    apiKind = parsed.kind;
    if (parsed.kind === 'remote' && storageGet(KEY_APPROVED) !== parsed.origin) {
      apiIssue = {
        code: 'remote_not_approved',
        message: fromLink
          ? `A link asked this page to send your logs to ${parsed.origin}. That is not done from a link. If you trust that server, add it in Settings.`
          : `${parsed.origin} has not been approved as a place to send your logs. Approve it in Settings, or clear the API address.`,
      };
    }
  }
  // The page itself came from another computer over plain http (a backend started with
  // --allow-remote): what is uploaded then crosses the network unencrypted.
  const loc = globalThis.location;
  const pageUnencrypted = Boolean(loc && loc.protocol === 'http:' && loc.hostname && !isLoopbackHost(loc.hostname));
  return { mode, apiBase: apiIssue ? '' : parsed.base, apiIssue, apiKind, rawApiBase: rawBase, pageUnencrypted };
}

/** Whether a non-local API origin has been approved by the user (Settings). */
export function approvedRemoteOrigin() {
  return storageGet(KEY_APPROVED);
}

/**
 * Save settings. `approveRemote` must be true to save a non-local https origin;
 * a refused address is not saved. Returns {ok: true} or {ok: false, message}.
 */
export function setConfig({ mode, apiBase, approveRemote = false }) {
  if (typeof apiBase === 'string') {
    const parsed = parseApiBase(apiBase, globalThis.location?.origin ?? '');
    if (!parsed.ok) return { ok: false, message: parsed.message };
    if (parsed.kind === 'remote') {
      if (!approveRemote) {
        return { ok: false, message: `Confirm that you trust ${parsed.origin} with your logs before saving it.` };
      }
      storageSet(KEY_APPROVED, parsed.origin);
    }
    storageSet(KEY_BASE, parsed.base);
    if (parsed.kind !== 'remote') storageRemove(KEY_APPROVED);
  }
  if (mode) storageSet(KEY_MODE, mode === 'live' ? 'live' : 'mock');
  return { ok: true };
}
