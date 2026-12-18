// Shared application state: backend limits, the current analysis and the
// results-table filters.

import { getResults, health } from './api.js';
import { FALLBACK_MAX_UPLOAD_BYTES, getConfig } from './config.js';
import { normalizeResult } from './model.js';
import { sessionGeneration } from './session.js';

const LAST_KEY = 'bla.lastAnalysis';

export const state = {
  /** normalised view model of the current analysis, or null */
  current: null,
  loading: false,
  /** last load error (ApiError or Error), or null */
  error: null,
  /** from GET /api/health; null until it has answered */
  limits: null,
  filters: { query: '', severities: new Set(), category: '', sortKey: 'index', sortDir: 'asc' },
};

const listeners = new Set();
export function subscribe(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}
function emit() {
  for (const fn of listeners) fn(state);
}

export function resetFilters() {
  state.filters = { query: '', severities: new Set(), category: '', sortKey: 'index', sortDir: 'asc' };
}

/** Upload size limit in bytes: the backend's (from /api/health) or the 5 MiB fallback. */
export function maxUploadBytes() {
  return state.limits?.maxUploadBytes ?? FALLBACK_MAX_UPLOAD_BYTES;
}

/** Ask the backend for its limits. Returns {ok, error?}; failures leave the fallback in place. */
export async function refreshLimits() {
  try {
    const { limits } = await health();
    state.limits = limits;
    return { ok: true };
  } catch (error) {
    state.limits = null;
    return { ok: false, error };
  }
}

// Only the id of the last analysis is kept, and only for this browser tab
// (sessionStorage: gone when the tab closes). An older version kept it in
// localStorage, which outlives the tab, so that copy is removed.
function clearLegacyLast() {
  try {
    globalThis.localStorage?.removeItem(LAST_KEY);
  } catch {
    /* ignore */
  }
}

function remember(id, mode) {
  clearLegacyLast();
  try {
    globalThis.sessionStorage?.setItem(LAST_KEY, JSON.stringify({ id, mode }));
  } catch {
    /* not persisted */
  }
}

function recall() {
  clearLegacyLast();
  try {
    const parsed = JSON.parse(globalThis.sessionStorage?.getItem(LAST_KEY) || 'null');
    return parsed && typeof parsed.id === 'string' ? parsed : null;
  } catch {
    return null;
  }
}

export function forgetLast() {
  clearLegacyLast();
  try {
    globalThis.sessionStorage?.removeItem(LAST_KEY);
  } catch {
    /* ignore */
  }
  state.current = null;
  state.error = null;
  emit();
}

/** Make a result we already hold (the POST /api/analyze response) the current analysis. */
export function adoptResult({ origin, raw }) {
  state.current = normalizeResult(raw, origin);
  state.error = null;
  resetFilters();
  if (state.current.id) remember(state.current.id, origin);
  emit();
  return state.current;
}

/** Fetch an analysis from the API (live or mock) and make it current. */
export async function loadAnalysis(analysisId) {
  const generation = sessionGeneration();
  state.loading = true;
  state.error = null;
  emit();
  try {
    const { origin, raw } = await getResults(analysisId);
    // Someone signed out (or in) while this was loading: the answer is not for the person now here.
    if (generation !== sessionGeneration()) return null;
    state.current = normalizeResult(raw, origin);
    resetFilters();
    remember(analysisId, origin);
    return state.current;
  } catch (error) {
    if (generation === sessionGeneration()) state.error = error;
    throw error;
  } finally {
    state.loading = false;
    emit();
  }
}

/** On page load: reopen the last analysis if it was made in the current mode. */
export async function restoreLast() {
  const last = recall();
  if (!last || last.mode !== getConfig().mode) return;
  try {
    await loadAnalysis(last.id);
  } catch {
    /* state.error is set; the dashboard shows it */
  }
}

export function lastAnalysisId() {
  return recall()?.id ?? null;
}
