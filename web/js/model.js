// Pure data logic: no DOM, no network. Unit-tested with node:test.
//
// normalizeResult() turns a results JSON document into the view model used by
// every screen. It only reads fields documented in docs/api-contract.md and
// never invents values. Unknown fields are ignored, as the contract requires.
import { displayName } from './safe.js';


export const SEVERITIES = ['ERROR', 'WARNING', 'INFO'];
const SEVERITY_RANK = { ERROR: 0, WARNING: 1, INFO: 2 };

// Friendly names for categories the analyzer currently emits. Unknown
// categories fall back to a prettified slug, so new backend categories
// appear in the UI without any frontend change.
const CATEGORY_LABELS = {
  hci: 'HCI command failures',
  firmware: 'Firmware loading errors',
  connection: 'Connection failures',
  pairing: 'Pairing problems',
  adapter: 'Adapter problems',
  controller: 'Controller resets',
  general: 'General',
};

export function categoryLabel(slug) {
  if (!slug) return '—';
  if (CATEGORY_LABELS[slug]) return CATEGORY_LABELS[slug];
  const text = String(slug).replace(/[-_]+/g, ' ');
  return text.charAt(0).toUpperCase() + text.slice(1);
}

function asCount(value) {
  return Number.isFinite(value) && value >= 0 ? value : 0;
}

function normalizeEntryBase(e) {
  return {
    timestamp: e && typeof e.timestamp === 'string' ? e.timestamp : null,
    source: e && typeof e.source === 'string' ? e.source : null,
    message: e && e.message != null ? String(e.message) : '',
  };
}

/**
 * @param {object} raw     results JSON from the backend (or a recorded fixture)
 * @param {'live'|'mock'} origin
 */
export function normalizeResult(raw, origin) {
  const severity = {};
  for (const s of SEVERITIES) severity[s] = asCount(raw.severity_counts?.[s]);

  const findings = (raw.findings || []).map((f) => ({
    rule: String(f.rule ?? ''),
    title: String(f.title ?? f.rule ?? 'Untitled finding'),
    category: f.category ? String(f.category) : null,
    severity: String(f.severity ?? '').toUpperCase() || null,
    count: asCount(f.count),
    advice: typeof f.advice === 'string' ? f.advice : '',
    firstSeen: f.first_seen ? normalizeEntryBase(f.first_seen) : null,
    lastSeen: f.last_seen ? normalizeEntryBase(f.last_seen) : null,
  }));

  const ruleCategory = new Map(findings.map((f) => [f.rule, f.category]));

  const entries = (raw.entries || []).map((e, index) => {
    const rules = Array.isArray(e.rules) ? e.rules.map(String) : [];
    const categories = [...new Set(rules.map((r) => ruleCategory.get(r)).filter(Boolean))];
    return {
      index,
      ...normalizeEntryBase(e),
      severity: String(e.severity ?? '').toUpperCase(),
      rules,
      categories,
      category: categories[0] ?? null,
    };
  });

  const sources = Object.entries(raw.sources || {})
    .map(([name, count]) => ({ name, count: asCount(count) }))
    .sort((a, b) => b.count - a.count);

  const total = asCount(raw.total_entries);
  const entriesTotal = Number.isFinite(raw.entries_total) ? raw.entries_total : total;

  const report = raw.report && typeof raw.report === 'object' ? raw.report : {};

  return {
    id: typeof raw.analysis_id === 'string' ? raw.analysis_id : null,
    origin,
    schemaVersion: raw.schema_version != null ? String(raw.schema_version) : null,
    source: typeof raw.source === 'string' ? displayName(raw.source, { fallback: '(unknown source)' }) : '(unknown source)',
    generatedAt: raw.generated_at ?? null,
    redacted: typeof raw.redacted === 'boolean' ? raw.redacted : null,
    upload: {
      sizeBytes: Number.isFinite(raw.upload?.size_bytes) ? raw.upload.size_bytes : null,
      unrecognisedLines: asCount(raw.upload?.unrecognised_lines),
      truncatedLines: asCount(raw.upload?.truncated_lines),
    },
    total,
    timeSpan: { first: raw.time_span?.first ?? null, last: raw.time_span?.last ?? null },
    severity,
    sources,
    findings,
    issueCount: findings.length,
    occurrenceCount: findings.reduce((sum, f) => sum + f.count, 0),
    topProblems: (raw.top_problems || []).map((p) => ({
      message: String(p.message ?? ''),
      severity: String(p.severity ?? '').toUpperCase(),
      count: asCount(p.count),
    })),
    warnings: (Array.isArray(raw.warnings) ? raw.warnings : []).map((w) => ({
      code: String(w?.code ?? ''),
      message: String(w?.message ?? ''),
      count: Number.isFinite(w?.count) ? w.count : null,
    })).filter((w) => w.message),
    entries,
    entriesTotal,
    entriesTruncated: raw.entries_truncated === true,
    report: {
      available: report.available === true,
      filename: typeof report.filename === 'string' ? report.filename : null,
      url: typeof report.url === 'string' ? report.url : null,
    },
    raw,
  };
}

/** "Showing 2,000 of 14,310 entries (errors and warnings first)" or null. */
export function truncationSummary(view) {
  if (!view.entriesTruncated) return null;
  const n = (v) => v.toLocaleString('en-US');
  return `Showing ${n(view.entries.length)} of ${n(view.entriesTotal)} entries (errors and warnings first).`;
}

export function categoriesIn(view) {
  const set = new Set();
  for (const f of view.findings) if (f.category) set.add(f.category);
  return [...set].sort();
}

// ---- Filtering and sorting -------------------------------------------------

/**
 * @param {Array} entries
 * @param {{query?: string, severities?: Set<string>|string[], category?: string}} f
 */
export function filterEntries(entries, { query = '', severities = [], category = '' } = {}) {
  const sev = severities instanceof Set ? severities : new Set(severities);
  const q = query.trim().toLowerCase();
  return entries.filter((e) => {
    if (sev.size && !sev.has(e.severity)) return false;
    if (category && !e.categories.includes(category)) return false;
    if (q) {
      const hay = `${e.message}\n${e.source ?? ''}\n${e.timestamp ?? ''}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

const ISO_RE = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:[.,](\d+))?(Z|[+-]\d{2}:?\d{2})?$/;

/** Parse timestamps that are unambiguous ISO-8601. Returns ms since epoch or null. */
export function parseIso(text) {
  if (typeof text !== 'string') return null;
  const m = ISO_RE.exec(text.trim());
  if (!m) return null;
  let tz = m[8] ?? 'Z';
  if (/^[+-]\d{4}$/.test(tz)) tz = `${tz.slice(0, 3)}:${tz.slice(3)}`;
  const frac = m[7] ? `.${m[7].slice(0, 3).padEnd(3, '0')}` : '';
  const ms = Date.parse(`${m[1]}-${m[2]}-${m[3]}T${m[4]}:${m[5]}:${m[6]}${frac}${tz}`);
  return Number.isNaN(ms) ? null : ms;
}

export const SORT_KEYS = ['index', 'severity', 'timestamp', 'source', 'category'];

export function sortEntries(entries, key = 'index', dir = 'asc') {
  const sign = dir === 'desc' ? -1 : 1;
  const text = (v) => (v ?? '').toLowerCase();
  const cmp = {
    index: (a, b) => a.index - b.index,
    severity: (a, b) => (SEVERITY_RANK[a.severity] ?? 9) - (SEVERITY_RANK[b.severity] ?? 9),
    source: (a, b) => text(a.source).localeCompare(text(b.source)),
    category: (a, b) => text(a.category).localeCompare(text(b.category)),
    timestamp: (a, b) => {
      const pa = parseIso(a.timestamp);
      const pb = parseIso(b.timestamp);
      if (pa !== null && pb !== null) return pa - pb;
      // Mixed or non-ISO timestamps (dmesg uptime, syslog "Dec 09 06:40:01")
      // are not comparable as time, so keep the log's own order.
      return a.index - b.index;
    },
  }[key] ?? ((a, b) => a.index - b.index);
  // Array.prototype.sort is stable; ties keep log order.
  return [...entries].sort((a, b) => sign * cmp(a, b) || a.index - b.index);
}

// ---- Chart data ------------------------------------------------------------

export function categoryDistribution(view) {
  const totals = new Map();
  for (const f of view.findings) {
    const key = f.category ?? 'uncategorised';
    totals.set(key, (totals.get(key) ?? 0) + f.count);
  }
  return [...totals.entries()]
    .map(([category, count]) => ({ category, label: categoryLabel(category), count }))
    .sort((a, b) => b.count - a.count);
}

/** Errors and warnings per source, from the entries that were returned. */
export function problemsBySource(view) {
  const map = new Map();
  for (const e of view.entries) {
    if (e.severity !== 'ERROR' && e.severity !== 'WARNING') continue;
    const name = e.source ?? '(unknown)';
    const row = map.get(name) ?? { source: name, ERROR: 0, WARNING: 0 };
    row[e.severity] += 1;
    map.set(name, row);
  }
  const rows = [...map.values()].sort((a, b) => b.ERROR + b.WARNING - (a.ERROR + a.WARNING));
  return { rows };
}

const BUCKETS = [
  [60_000, '1 minute'],
  [5 * 60_000, '5 minutes'],
  [15 * 60_000, '15 minutes'],
  [3_600_000, '1 hour'],
  [6 * 3_600_000, '6 hours'],
  [86_400_000, '1 day'],
];

/**
 * Event timeline. Only possible when most entries carry ISO-8601 timestamps;
 * dmesg uptime stamps and syslog "Dec 09 06:40:01" stamps are not absolute
 * times, so for those logs the result is { supported: false } and the UI
 * says why instead of drawing a misleading chart.
 */
export function buildTimeline(view) {
  const points = [];
  for (const e of view.entries) {
    const t = parseIso(e.timestamp);
    if (t !== null) points.push({ t, severity: e.severity });
  }
  if (points.length < 2 || points.length < view.entries.length * 0.5) {
    return {
      supported: false,
      reason: 'Most entries have no absolute ISO-8601 timestamp (for example dmesg uptime or syslog-style stamps), so a timeline would be misleading.',
    };
  }
  const min = Math.min(...points.map((p) => p.t));
  const max = Math.max(...points.map((p) => p.t));
  const span = Math.max(max - min, 1);
  const [size, bucketName] = BUCKETS.find(([ms]) => span / ms <= 60) ?? BUCKETS[BUCKETS.length - 1];
  const start = Math.floor(min / size) * size;
  const count = Math.floor((max - start) / size) + 1;
  const series = { ERROR: Array(count).fill(0), WARNING: Array(count).fill(0), INFO: Array(count).fill(0) };
  for (const p of points) {
    if (series[p.severity]) series[p.severity][Math.floor((p.t - start) / size)] += 1;
  }
  const withDate = size >= 86_400_000 || max - min >= 86_400_000;
  const labels = Array.from({ length: count }, (_, i) => {
    const iso = new Date(start + i * size).toISOString();
    return withDate ? `${iso.slice(5, 10)} ${iso.slice(11, 16)}` : iso.slice(11, 16);
  });
  return { supported: true, bucketName, labels, series, skipped: view.entries.length - points.length };
}

// ---- History (GET /api/results) --------------------------------------------------

/** One history list item (agreed contract fields only) as a flat row for the table. */
export function historyRow(item) {
  const sc = item.severity_counts || {};
  const report = item.report || {};
  return {
    id: item.analysis_id,
    source: displayName(item.source),
    generatedAt: item.generated_at,
    expiresAt: item.expires_at ?? null,
    redacted: item.redacted,
    total: item.total_entries,
    errors: sc.ERROR ?? 0,
    warnings: sc.WARNING ?? 0,
    findings: item.finding_count,
    report: { available: Boolean(report.available), filename: report.filename ?? null, url: report.url ?? null },
  };
}

/** Paging facts for "Showing 51-100 of 120" and the Previous/Next buttons. */
export function pageInfo({ total, limit, offset }) {
  const count = Math.max(0, Math.min(limit, total - offset));
  return {
    from: count ? offset + 1 : 0,
    to: offset + count,
    total,
    hasPrev: offset > 0,
    hasNext: offset + limit < total,
    prevOffset: Math.max(0, offset - limit),
    nextOffset: offset + limit,
    // Offset of the last page, used when deleting emptied the current one.
    lastOffset: total > 0 ? Math.floor((total - 1) / limit) * limit : 0,
  };
}

/** "45 minutes", "6 hours", "30 days" for a retention time in seconds (null when unusable). */
export function durationText(seconds) {
  if (!Number.isFinite(seconds) || seconds <= 0) return null;
  const unit = (n, name) => `${n} ${name}${n === 1 ? '' : 's'}`;
  if (seconds < 5400) return unit(Math.max(1, Math.round(seconds / 60)), 'minute');
  if (seconds < 48 * 3600) return unit(Math.round(seconds / 3600), 'hour');
  return unit(Math.round(seconds / 86400), 'day');
}
