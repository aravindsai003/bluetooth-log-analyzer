// Compare tab logic with no DOM: checking and normalising GET /api/compare (contract section 3.8),
// the labels the page shows, and which upload a 400 or 404 is about. Pure functions, unit-tested.

export const DEFAULT_LABELS = Object.freeze({ baseline: 'Baseline (N-1)', candidate: 'Candidate (N)' });
export const SLOT_TITLES = Object.freeze({ baseline: 'Baseline (older build, N-1)', candidate: 'Candidate (newer build, N)' });
export const MAX_LABEL_LENGTH = 60; // the server cuts labels to 60 characters; the input says so up front

const ID_RE = /^[0-9a-f]{32}$/;
const STATUSES = ['new', 'fixed', 'still_present'];
const TRENDS = ['worse', 'better', 'same'];
const SEVERITIES = ['ERROR', 'WARNING', 'INFO'];

const isObject = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);
const isCount = (v) => Number.isFinite(v) && v >= 0;
const text = (v) => (typeof v === 'string' ? v : '');
const numberOrNull = (v) => (Number.isFinite(v) ? v : null);

function side(raw, problems, where) {
  if (raw === null || raw === undefined) return null;
  if (!isObject(raw) || !isCount(raw.count)) {
    problems.push(`${where} is not a count`);
    return null;
  }
  const seen = (s) => (isObject(s) ? { timestamp: s.timestamp == null ? null : text(s.timestamp), source: s.source == null ? null : text(s.source), message: text(s.message) } : null);
  return { count: raw.count, per1000: numberOrNull(raw.per_1000), firstSeen: seen(raw.first_seen), lastSeen: seen(raw.last_seen) };
}

const KERNEL_RE = /^[A-Za-z0-9._+~:-]{1,80}$/; // the backend keeps only the version word

function build(raw, problems, where) {
  if (!isObject(raw) || typeof raw.label !== 'string') {
    problems.push(`${where} is missing`);
    return { analysisId: null, label: where, source: '', totalEntries: null, severity: {}, findingCount: null, redacted: null, kernelVersion: null };
  }
  return {
    analysisId: ID_RE.test(text(raw.analysis_id)) ? raw.analysis_id : null,
    label: raw.label,
    source: text(raw.source),
    totalEntries: numberOrNull(raw.total_entries),
    severity: isObject(raw.severity_counts) ? raw.severity_counts : {},
    findingCount: numberOrNull(raw.finding_count),
    redacted: typeof raw.redacted === 'boolean' ? raw.redacted : null,
    kernelVersion: typeof raw.kernel_version === 'string' && KERNEL_RE.test(raw.kernel_version) ? raw.kernel_version : null,
  };
}

/**
 * Check a comparison object against section 3.8 and return a normalised copy for the page.
 * @returns {{ok: true, view: object} | {ok: false, problems: string[]}}
 */
export function validateComparison(raw) {
  const problems = [];
  if (!isObject(raw)) return { ok: false, problems: ['the answer is not an object'] };

  const verdictRaw = isObject(raw.verdict) ? raw.verdict : {};
  if (verdictRaw.status !== 'pass' && verdictRaw.status !== 'fail') problems.push('verdict.status is not pass or fail');
  const summaryRaw = isObject(raw.summary) ? raw.summary : {};
  const summary = {};
  for (const key of ['new', 'fixed', 'still_present', 'worse', 'better', 'same']) {
    if (!isCount(summaryRaw[key])) problems.push(`summary.${key} is not a count`);
    summary[key] = isCount(summaryRaw[key]) ? summaryRaw[key] : 0;
  }
  if (!Array.isArray(raw.problems)) problems.push('problems is not a list');

  const list = [];
  for (const [i, p] of (Array.isArray(raw.problems) ? raw.problems : []).entries()) {
    if (!isObject(p) || !STATUSES.includes(p.status) || typeof p.rule !== 'string' || typeof p.title !== 'string') {
      problems.push(`problems[${i}] is not a problem`);
      continue;
    }
    if (p.trend != null && !TRENDS.includes(p.trend)) problems.push(`problems[${i}].trend is not worse, better or same`);
    list.push({
      rule: p.rule,
      title: p.title,
      category: text(p.category),
      severity: SEVERITIES.includes(p.severity) ? p.severity : 'UNKNOWN',
      advice: text(p.advice),
      status: p.status,
      trend: TRENDS.includes(p.trend) ? p.trend : null,
      delta: Number.isFinite(p.delta) ? p.delta : null,
      baseline: side(p.baseline, problems, `problems[${i}].baseline`),
      candidate: side(p.candidate, problems, `problems[${i}].candidate`),
    });
  }

  const unmatched = isObject(raw.unmatched_errors)
    ? { baseline: numberOrNull(raw.unmatched_errors.baseline), candidate: numberOrNull(raw.unmatched_errors.candidate) }
    : null; // null means "unknown", never zero

  const logSize = isObject(raw.log_size)
    ? { baselineEntries: numberOrNull(raw.log_size.baseline_entries), candidateEntries: numberOrNull(raw.log_size.candidate_entries), ratio: numberOrNull(raw.log_size.ratio), comparable: raw.log_size.comparable === false ? false : raw.log_size.comparable === true ? true : null }
    : null;

  const severity = [];
  if (isObject(raw.severity_counts)) {
    for (const level of SEVERITIES) {
      const row = raw.severity_counts[level];
      if (isObject(row)) severity.push({ level, baseline: numberOrNull(row.baseline), candidate: numberOrNull(row.candidate), delta: numberOrNull(row.delta) });
    }
  }

  const categories = (Array.isArray(raw.categories) ? raw.categories : []).filter(isObject).map((c) => ({
    category: text(c.category),
    new: isCount(c.new) ? c.new : 0,
    fixed: isCount(c.fixed) ? c.fixed : 0,
    stillPresent: isCount(c.still_present) ? c.still_present : 0,
    baselineCount: numberOrNull(c.baseline_count),
    candidateCount: numberOrNull(c.candidate_count),
    outcome: text(c.outcome),
  }));

  const warnings = (Array.isArray(raw.warnings) ? raw.warnings : []).filter((w) => isObject(w) && typeof w.message === 'string').map((w) => ({ code: text(w.code), message: w.message }));

  const reportRaw = isObject(raw.report) ? raw.report : {};
  const report = { available: reportRaw.available === true, filename: typeof reportRaw.filename === 'string' ? reportRaw.filename : null, url: typeof reportRaw.url === 'string' ? reportRaw.url : null };

  const baselineView = build(raw.baseline, problems, 'Baseline');
  const candidateView = build(raw.candidate, problems, 'Candidate');
  if (problems.length) return { ok: false, problems };
  return {
    ok: true,
    view: {
      generatedAt: text(raw.generated_at),
      baseline: baselineView,
      candidate: candidateView,
      verdict: { status: verdictRaw.status, outcome: text(verdictRaw.outcome), reasons: (Array.isArray(verdictRaw.reasons) ? verdictRaw.reasons : []).filter((r) => typeof r === 'string') },
      summary,
      problems: list, // exactly the order the API returned: regressions first
      categories,
      severity,
      logSize,
      unmatched,
      warnings,
      report,
    },
  };
}

/** The badge a problem row gets: new, fixed, or (for a problem in both builds) worse, better or same. */
export function problemBadge(problem) {
  if (problem.status === 'new') return { key: 'new', label: 'New' };
  if (problem.status === 'fixed') return { key: 'fixed', label: 'Fixed' };
  if (problem.trend === 'worse') return { key: 'worse', label: 'Worse' };
  if (problem.trend === 'better') return { key: 'better', label: 'Better' };
  return { key: 'same', label: problem.trend === 'same' ? 'Same' : 'Still present' };
}

/** Problems that get example log lines: new ones and ones that got worse (they have candidate lines). */
export function exampleProblems(view) {
  return view.problems.filter((p) => (p.status === 'new' || p.trend === 'worse') && p.candidate && (p.candidate.firstSeen || p.candidate.lastSeen));
}

/** "5 (277.78 per 1,000)" or "not present". */
export function countWithRate(side) {
  if (!side) return 'not present';
  const rate = side.per1000 === null ? '' : ` (${formatRate(side.per1000)} per 1,000)`;
  return `${side.count.toLocaleString('en-US')}${rate}`;
}

export function formatRate(n) {
  return Number.isFinite(n) ? n.toLocaleString('en-US', { maximumFractionDigits: 2 }) : '—';
}

/** A signed change such as "+3", "-1" or "0". */
export function formatDelta(n) {
  if (!Number.isFinite(n)) return '—';
  return n > 0 ? `+${n}` : String(n);
}

/** "unknown" for null (the backend could not say), else the number. Never shows null as zero. */
export function unmatchedText(value) {
  return Number.isFinite(value) ? value.toLocaleString('en-US') : 'unknown';
}

/**
 * Which slot a 400 or 404 from GET /api/compare is about (error.details.field), and what to tell the person.
 * Returns null when the error is not one of those, or names no known field.
 * @returns {{slot: 'baseline'|'candidate', title: string, text: string, clear: boolean}|null}
 */
export function slotProblem(error) {
  if (!error || error.name !== 'ApiError' || error.kind !== 'http') return null;
  if (error.status !== 400 && error.status !== 404) return null;
  const field = error.details && error.details.field;
  if (field !== 'baseline' && field !== 'candidate') return null;
  const name = field === 'baseline' ? 'baseline (older build)' : 'candidate (newer build)';
  if (error.status === 404) {
    return { slot: field, title: `The ${field} analysis is gone`, text: `The ${name} analysis no longer exists: it expired, was deleted, or is not yours. Upload the ${field} log again: press “Compare builds” (the file is still selected), or choose another file first.`, clear: true };
  }
  return { slot: field, title: `The ${field} cannot be compared`, text: `The backend did not accept the ${name} analysis for this comparison. Upload the ${field} log again: press “Compare builds” (the file is still selected), or choose another file first.`, clear: true };
}

/** Labels to send: only what the person typed (trimmed, cut to 60), or null so the backend uses its default. */
export function labelToSend(raw) {
  const value = String(raw ?? '').replace(/\s+/g, ' ').trim().slice(0, MAX_LABEL_LENGTH);
  return value || null;
}

/** Query string for GET /api/compare. Labels are included only when typed. */
export function compareQuery({ baseline, candidate, baselineLabel = null, candidateLabel = null }) {
  const q = new URLSearchParams();
  q.set('baseline', baseline);
  q.set('candidate', candidate);
  const b = labelToSend(baselineLabel);
  const c = labelToSend(candidateLabel);
  if (b) q.set('baseline_label', b);
  if (c) q.set('candidate_label', c);
  return q.toString();
}

/** A report.url the page may follow: our own compare report endpoint with both ids and nothing else odd. */
export function isCompareReportUrl(url) {
  if (typeof url !== 'string' || !url.startsWith('/api/compare/report?') || url.length > 600) return false;
  const query = url.slice('/api/compare/report?'.length);
  if (!/^[A-Za-z0-9_.~%+=&-]*$/.test(query)) return false;
  const params = new URLSearchParams(query);
  return ID_RE.test(params.get('baseline') || '') && ID_RE.test(params.get('candidate') || '');
}
