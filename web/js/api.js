// API client. The ONLY module that talks to the backend (or to mock fixtures).
//
// Contract: docs/api-contract.md in the repository root (single source of truth).
// Every successful call returns an `origin` of "live" or "mock" so the UI can
// never present mock data as a real result.

import { getConfig, TIMEOUTS_MS } from './config.js';

export class ApiError extends Error {
  /**
   * @param {'network'|'timeout'|'http'|'invalid_response'|'bad_request'} kind
   * @param {string} message  shown to the user (the backend's error.message when there is one)
   * @param {{status?: number|null, code?: string|null, details?: object|null, detail?: string|null, url?: string|null}} extra
   *   `code` and `details` come from the backend's error envelope
   *   {"error": {"code", "message", "details"}}; `detail` is free text for diagnostics.
   */
  constructor(kind, message, { status = null, code = null, details = null, detail = null, url = null } = {}) {
    super(message);
    this.name = 'ApiError';
    this.kind = kind;
    this.status = status;
    this.code = code;
    this.details = details;
    this.detail = detail;
    this.url = url;
  }
}

/** Shown when a stored result is gone (results live 1 hour or until a backend restart). */
export const EXPIRED_MESSAGE = 'This analysis has expired. Please upload the log again.';

const MOCK_BASE = new URL('../mock/', import.meta.url);
const ANALYSIS_ID_RE = /^[0-9a-f]{32}$/;
// report.url is "relative to the base URL" per the contract; only ever follow
// one that points at our own results API.
const REPORT_URL_RE = /^\/api\/results\/[0-9a-f]{32}\/report$/;

function joinUrl(base, path) {
  return `${base.replace(/\/+$/, '')}${path}`;
}

async function request(path, { method = 'GET', body, timeoutMs, expect = 'json', notFoundMeansExpired = false } = {}) {
  const { apiBase } = getConfig();
  const url = joinUrl(apiBase, path);
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);

  let response;
  try {
    response = await fetch(url, { method, body, signal: controller.signal });
  } catch (error) {
    if (error && error.name === 'AbortError') {
      throw new ApiError('timeout', `The backend did not answer within ${Math.round(timeoutMs / 1000)} seconds.`, { url });
    }
    throw new ApiError(
      'network',
      'Could not reach the backend. Check that it is running, the API base URL is right, and CORS allows this page.',
      { url, detail: String(error && error.message ? error.message : error) },
    );
  } finally {
    clearTimeout(timer);
  }

  if (!response.ok) throw await httpError(response, url, notFoundMeansExpired);

  if (expect === 'text') {
    return { text: await response.text(), headers: response.headers };
  }

  try {
    return { data: await response.json(), headers: response.headers };
  } catch {
    throw new ApiError('invalid_response', 'The backend answered with something that is not valid JSON.', {
      status: response.status,
      url,
    });
  }
}

/**
 * Build an ApiError from a non-2xx response. The contract says every error
 * body is {"error": {"code", "message", "details"}}; anything else (a proxy's
 * HTML page, say) falls back to the HTTP status line.
 */
async function httpError(response, url, notFoundMeansExpired) {
  const statusLine = `Backend returned HTTP ${response.status}${response.statusText ? ` ${response.statusText}` : ''}`;
  let code = null;
  let details = null;
  let message = null;
  let rawText = '';
  try {
    rawText = await response.text();
    const parsed = JSON.parse(rawText);
    const envelope = parsed && typeof parsed === 'object' ? parsed.error : null;
    if (envelope && typeof envelope === 'object') {
      code = typeof envelope.code === 'string' ? envelope.code : null;
      message = typeof envelope.message === 'string' && envelope.message ? envelope.message : null;
      details = envelope.details && typeof envelope.details === 'object' ? envelope.details : {};
    }
  } catch {
    /* not JSON */
  }

  if (code === 'not_found' && notFoundMeansExpired) message = EXPIRED_MESSAGE;
  if (!message) message = rawText && !rawText.trimStart().startsWith('<') ? `${statusLine}: ${rawText.slice(0, 200)}` : statusLine;
  return new ApiError('http', message, { status: response.status, code, details, url });
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

// ---- Mock mode ---------------------------------------------------------------
// Fixtures in web/mock/ are real backend output (web/dev/make_mock_fixtures.py).

let mockIndexPromise = null;

async function fetchMockFile(file, kind) {
  const url = new URL(file, MOCK_BASE).href;
  let response;
  try {
    response = await fetch(url);
  } catch (error) {
    throw new ApiError('network', 'Could not load the mock fixture.', { url, detail: String(error) });
  }
  if (!response.ok) {
    throw new ApiError('http', `Mock fixture not found (HTTP ${response.status}).`, { status: response.status, url });
  }
  if (kind === 'text') return response.text();
  try {
    return await response.json();
  } catch {
    throw new ApiError('invalid_response', 'Mock fixture is not valid JSON.', { url });
  }
}

function mockIndex() {
  if (!mockIndexPromise) mockIndexPromise = fetchMockFile('index.json', 'json').catch((e) => { mockIndexPromise = null; throw e; });
  return mockIndexPromise;
}

async function mockFixtureById(analysisId) {
  const index = await mockIndex();
  const entry = Object.entries(index.fixtures || {}).find(([, f]) => f.analysis_id === analysisId);
  if (!entry) {
    throw new ApiError('http', EXPIRED_MESSAGE, { status: 404, code: 'not_found', details: {} });
  }
  return { name: entry[0], info: entry[1] };
}

/** Mock analysis ignores file contents; it only picks a fixture by file name. */
export function pickMockName(fileName) {
  const name = String(fileName || '').toLowerCase();
  if (name.includes('large') || name.includes('big')) return 'mock-large';
  if (name.includes('json')) return 'mock-journal-json';
  if (name.includes('dmesg')) return 'mock-dmesg';
  return 'mock-journal';
}

/**
 * Check a results document for what the UI cannot work without. Everything
 * else is optional. Returns a list of problems (empty = valid).
 */
export function validateResults(raw) {
  const problems = [];
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return ['response is not a JSON object'];
  if (typeof raw.total_entries !== 'number') problems.push('total_entries (number) is missing');
  if (!raw.severity_counts || typeof raw.severity_counts !== 'object') problems.push('severity_counts (object) is missing');
  if (!Array.isArray(raw.findings)) problems.push('findings (array) is missing');
  if (!Array.isArray(raw.entries)) problems.push('entries (array) is missing');
  return problems;
}

function checked(raw) {
  const problems = validateResults(raw);
  if (problems.length) {
    throw new ApiError('invalid_response', `Results are missing required fields: ${problems.join('; ')}.`, {
      detail: problems.join('; '),
    });
  }
  return raw;
}

// ---- Public API -----------------------------------------------------------------

/**
 * GET /api/health
 * @returns {{origin, limits: {maxUploadBytes: number|null, maxResultEntries: number|null, resultTtlSeconds: number|null}}}
 */
export async function health() {
  const { mode } = getConfig();
  let data;
  if (mode === 'mock') {
    const index = await mockIndex();
    data = await fetchMockFile(index.health, 'json');
  } else {
    ({ data } = await request('/api/health', { timeoutMs: TIMEOUTS_MS.health }));
  }
  if (!data || typeof data !== 'object' || data.status !== 'ok') {
    throw new ApiError('invalid_response', 'Health response did not contain {"status": "ok"}.');
  }
  const limits = data.limits && typeof data.limits === 'object' ? data.limits : {};
  const num = (v) => (Number.isFinite(v) && v > 0 ? v : null);
  return {
    origin: mode,
    limits: {
      maxUploadBytes: num(limits.max_upload_bytes),
      maxResultEntries: num(limits.max_result_entries),
      resultTtlSeconds: num(limits.result_ttl_seconds),
    },
  };
}

/**
 * POST /api/analyze  (multipart/form-data: file, redact)
 * The backend answers 201 with the complete result, so no second request is needed.
 * @returns {{origin: 'live'|'mock', raw: object}}
 */
export async function analyze(file, { redact = true } = {}) {
  if (!(file instanceof Blob)) throw new ApiError('bad_request', 'No file was provided.');
  const { mode } = getConfig();

  if (mode === 'mock') {
    await sleep(900);
    const index = await mockIndex();
    const name = pickMockName(file.name);
    const raw = await fetchMockFile(`${name}.json`, 'json');
    if (!index.fixtures?.[name]) throw new ApiError('invalid_response', `Mock index has no entry for ${name}.`);
    return { origin: 'mock', raw: checked(raw) };
  }

  const form = new FormData();
  form.append('file', file, file.name);
  form.append('redact', redact ? 'true' : 'false');
  const { data } = await request('/api/analyze', { method: 'POST', body: form, timeoutMs: TIMEOUTS_MS.analyze });
  checked(data);
  if (typeof data.analysis_id !== 'string' || !ANALYSIS_ID_RE.test(data.analysis_id)) {
    throw new ApiError('invalid_response', 'Analyze response did not contain a valid analysis_id.');
  }
  return { origin: 'live', raw: data };
}

/** GET /api/results/{analysis_id}. A 404 means unknown or expired. */
export async function getResults(analysisId) {
  const { mode } = getConfig();
  if (!ANALYSIS_ID_RE.test(String(analysisId))) {
    throw new ApiError('http', EXPIRED_MESSAGE, { status: 404, code: 'not_found', details: {} });
  }
  if (mode === 'mock') {
    await sleep(250);
    const { name } = await mockFixtureById(analysisId);
    return { origin: 'mock', raw: checked(await fetchMockFile(`${name}.json`, 'json')) };
  }
  const { data } = await request(`/api/results/${analysisId}`, { timeoutMs: TIMEOUTS_MS.results, notFoundMeansExpired: true });
  return { origin: 'live', raw: checked(data) };
}

/** Extract filename from a Content-Disposition header, or null. */
export function filenameFromDisposition(header) {
  if (!header) return null;
  const quoted = /filename="([^"]+)"/i.exec(header);
  const bare = /filename=([^;\s]+)/i.exec(header);
  const name = (quoted && quoted[1]) || (bare && bare[1]) || null;
  // Only a plain file name is acceptable: no path parts.
  return name && /^[A-Za-z0-9._-]{1,100}$/.test(name) ? name : null;
}

/**
 * GET the Markdown report. `reportUrl` is result.report.url (relative to the
 * base URL); `fallbackFilename` is result.report.filename.
 * @returns {{origin, text: string, filename: string|null}}
 */
export async function getReport(analysisId, { reportUrl = null, fallbackFilename = null } = {}) {
  const { mode } = getConfig();
  let text;
  let filename;
  if (mode === 'mock') {
    await sleep(150);
    const { info } = await mockFixtureById(analysisId);
    text = await fetchMockFile(info.report_file, 'text');
    filename = filenameFromDisposition(info.content_disposition);
  } else {
    const path = reportUrl && REPORT_URL_RE.test(reportUrl) ? reportUrl : `/api/results/${analysisId}/report`;
    if (!ANALYSIS_ID_RE.test(String(analysisId))) {
      throw new ApiError('http', EXPIRED_MESSAGE, { status: 404, code: 'not_found', details: {} });
    }
    const res = await request(path, { expect: 'text', timeoutMs: TIMEOUTS_MS.report, notFoundMeansExpired: true });
    text = res.text;
    filename = filenameFromDisposition(res.headers.get('content-disposition'));
  }
  if (!text || !text.trim()) throw new ApiError('invalid_response', 'The report is empty.');
  return { origin: mode, text, filename: filename || (/^[A-Za-z0-9._-]{1,100}$/.test(fallbackFilename || '') ? fallbackFilename : null) };
}
