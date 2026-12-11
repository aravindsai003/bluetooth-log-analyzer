// Shared application state: the current analysis and the results-table filters.

import { getResults } from './api.js';
import { getConfig } from './config.js';
import { normalizeResult } from './model.js';

const LAST_KEY = 'bla.lastAnalysis';

export const state = {
  /** normalised view model of the current analysis, or null */
  current: null,
  loading: false,
  /** last load error (ApiError or Error), or null */
  error: null,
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

function remember(id, mode) {
  try {
    globalThis.localStorage?.setItem(LAST_KEY, JSON.stringify({ id, mode }));
  } catch {
    /* not persisted */
  }
}

function recall() {
  try {
    const parsed = JSON.parse(globalThis.localStorage?.getItem(LAST_KEY) || 'null');
    return parsed && typeof parsed.id === 'string' ? parsed : null;
  } catch {
    return null;
  }
}

export function forgetLast() {
  try {
    globalThis.localStorage?.removeItem(LAST_KEY);
  } catch {
    /* ignore */
  }
  state.current = null;
  state.error = null;
  emit();
}

/** Fetch an analysis from the API (live or mock) and make it current. */
export async function loadAnalysis(analysisId) {
  state.loading = true;
  state.error = null;
  emit();
  try {
    const { origin, raw } = await getResults(analysisId);
    state.current = normalizeResult(raw, origin, analysisId);
    resetFilters();
    remember(analysisId, origin);
    return state.current;
  } catch (error) {
    state.error = error;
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
    /* state.error is set; the dashboard shows it with a retry button */
  }
}

export function lastAnalysisId() {
  return recall()?.id ?? null;
}
