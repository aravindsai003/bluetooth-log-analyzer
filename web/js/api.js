// API client. The ONLY module that talks to the backend (or to mock fixtures).
//
// Proposed contract (not yet confirmed by Account 1) is documented in
// web/API_CONTRACT.md. Every successful call returns an `origin` of "live"
// or "mock" so the UI can never present mock data as a real result.

import { getConfig, TIMEOUTS_MS } from './config.js';

export class ApiError extends Error {
  /**
   * @param {'network'|'timeout'|'http'|'invalid_response'|'bad_request'} kind
   */
  constructor(kind, message, { status = null, detail = null, url = null } = {}) {
    super(message);
    this.name = 'ApiError';
    this.kind = kind;
    this.status = status;
    this.detail = detail;
    this.url = url;
  }
}

const MOCK_ID_RE = /^mock-[a-z0-9-]+$/;
const MOCK_BASE = new URL('../mock/', import.meta.url);

function joinUrl(base, path) {
  return `${base.replace(/\/+$/, '')}${path}`;
}

async function request(path, { method = 'GET', body, timeoutMs, expect = 'json' } = {}) {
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

  if (!response.ok) {
    throw new ApiError('http', await describeHttpError(response), {
      status: response.status,
      url,
    });
  }

  if (expect === 'text') {
    const text = await response.text();
    return { text, contentType: response.headers.get('content-type') || '' };
  }

  try {
    return await response.json();
  } catch {
    throw new ApiError('invalid_response', 'The backend answered with something that is not valid JSON.', {
      status: response.status,
      url,
    });
  }
}

// Error bodies are not part of the confirmed contract, so accept a few shapes
// and always fall back to the HTTP status line.
async function describeHttpError(response) {
  const base = `Backend returned HTTP ${response.status}${response.statusText ? ` ${response.statusText}` : ''}`;
  try {
    const text = await response.text();
    if (!text) return base;
    try {
      const parsed = JSON.parse(text);
      const message =
        (parsed && parsed.error && (parsed.error.message || (typeof parsed.error === 'string' && parsed.error))) ||
        (parsed && (parsed.message || parsed.detail));
      if (typeof message === 'string' && message) return `${base}: ${message}`;
    } catch {
      /* not JSON */
    }
    return `${base}: ${text.slice(0, 200)}`;
  } catch {
    return base;
  }
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function fetchMock(file, kind) {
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
  if (kind === 'text') return { text: await response.text() };
  try {
    return await response.json();
  } catch {
    throw new ApiError('invalid_response', 'Mock fixture is not valid JSON.', { url });
  }
}

/** Mock analysis ignores file contents; it only picks a fixture by file name. */
export function pickMockId(fileName) {
  const name = String(fileName || '').toLowerCase();
  if (name.includes('json')) return 'mock-journal-json';
  if (name.includes('dmesg')) return 'mock-dmesg';
  return 'mock-legacy-shape';
}

/**
 * Minimal structural check of a results document. Only fields the UI cannot
 * work without are required; everything else is optional and handled by
 * model.js. Returns a list of problems (empty = valid).
 */
export function validateResults(raw) {
  const problems = [];
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return ['response is not a JSON object'];
  if (typeof raw.total_entries !== 'number') problems.push('total_entries (number) is missing');
  if (!raw.severity_counts || typeof raw.severity_counts !== 'object') problems.push('severity_counts (object) is missing');
  if (!Array.isArray(raw.findings)) problems.push('findings (array) is missing');
  return problems;
}

// ---- Public API -----------------------------------------------------------

/** GET /api/health */
export async function health() {
  const { mode } = getConfig();
  if (mode === 'mock') return { origin: 'mock', ok: true };
  const data = await request('/api/health', { timeoutMs: TIMEOUTS_MS.health });
  if (!data || typeof data !== 'object' || data.status !== 'ok') {
    throw new ApiError('invalid_response', 'Health response did not contain {"status": "ok"}.');
  }
  return { origin: 'live', ok: true };
}

/**
 * POST /api/analyze  (multipart/form-data: file, redact)
 * @returns {{origin: 'live'|'mock', analysisId: string}}
 */
export async function analyze(file, { redact = true } = {}) {
  if (!(file instanceof Blob)) throw new ApiError('bad_request', 'No file was provided.');
  const { mode } = getConfig();

  if (mode === 'mock') {
    await sleep(900);
    return { origin: 'mock', analysisId: pickMockId(file.name) };
  }

  const form = new FormData();
  form.append('file', file, file.name);
  form.append('redact', redact ? 'true' : 'false');
  const data = await request('/api/analyze', { method: 'POST', body: form, timeoutMs: TIMEOUTS_MS.analyze });
  const id = data && data.analysis_id;
  if (typeof id !== 'string' || !id) {
    throw new ApiError('invalid_response', 'Analyze response did not contain an analysis_id string.');
  }
  return { origin: 'live', analysisId: id };
}

/** GET /api/results/{analysis_id} */
export async function getResults(analysisId) {
  const { mode } = getConfig();
  let raw;
  if (mode === 'mock') {
    if (!MOCK_ID_RE.test(analysisId)) {
      throw new ApiError('bad_request', `"${analysisId}" is not a mock analysis id. Switch to live mode or run a new analysis.`);
    }
    await sleep(250);
    raw = await fetchMock(`${analysisId}.json`, 'json');
  } else {
    raw = await request(`/api/results/${encodeURIComponent(analysisId)}`, { timeoutMs: TIMEOUTS_MS.results });
  }
  const problems = validateResults(raw);
  if (problems.length) {
    throw new ApiError('invalid_response', `Results are missing required fields: ${problems.join('; ')}.`, {
      detail: problems.join('; '),
    });
  }
  return { origin: mode, raw };
}

/** GET /api/results/{analysis_id}/report  (Markdown text) */
export async function getReport(analysisId) {
  const { mode } = getConfig();
  let text;
  if (mode === 'mock') {
    if (!MOCK_ID_RE.test(analysisId)) {
      throw new ApiError('bad_request', `"${analysisId}" is not a mock analysis id.`);
    }
    await sleep(150);
    ({ text } = await fetchMock(`${analysisId}.report.md`, 'text'));
  } else {
    ({ text } = await request(`/api/results/${encodeURIComponent(analysisId)}/report`, {
      expect: 'text',
      timeoutMs: TIMEOUTS_MS.report,
    }));
  }
  if (!text || !text.trim()) {
    throw new ApiError('invalid_response', 'The report is empty.');
  }
  return { origin: mode, text };
}
