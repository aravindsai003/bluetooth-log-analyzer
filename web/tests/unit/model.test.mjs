// MOCK-DATA unit tests: pure logic against recorded fixtures (real backend output
// captured by web/dev/make_mock_fixtures.py). No backend involved at test time.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import {
  normalizeResult, filterEntries, sortEntries, buildTimeline, parseIso,
  categoryDistribution, problemsBySource, categoriesIn, categoryLabel, truncationSummary,
} from '../../js/model.js';

const dir = path.dirname(fileURLToPath(import.meta.url));
const raw = (name) => JSON.parse(readFileSync(path.join(dir, '../../mock', `${name}.json`), 'utf8'));
const view = (name) => normalizeResult(raw(name), 'mock');

test('normalizeResult: every number comes straight from the document', () => {
  for (const name of ['mock-dmesg', 'mock-journal', 'mock-journal-json', 'mock-large']) {
    const r = raw(name);
    const v = view(name);
    assert.equal(v.total, r.total_entries, name);
    assert.deepEqual(v.severity, r.severity_counts, name);
    assert.equal(v.issueCount, r.finding_count, name);
    assert.equal(v.issueCount, r.findings.length, name);
    assert.equal(v.entries.length, r.entries.length, name);
    assert.equal(v.entriesTotal, r.entries_total, name);
    assert.equal(v.entriesTruncated, r.entries_truncated, name);
    assert.equal(v.id, r.analysis_id, name);
    assert.equal(v.schemaVersion, '1.0', name);
    assert.equal(v.redacted, true, name);
    assert.equal(v.report.url, r.report.url, name);
    assert.equal(v.occurrenceCount, r.findings.reduce((s, f) => s + f.count, 0), name);
    assert.equal(v.origin, 'mock');
  }
});

test('normalizeResult: warnings, upload facts and last_seen are carried through', () => {
  const v = view('mock-large');
  assert.deepEqual(v.warnings.map((w) => w.code), ['truncated_lines', 'unrecognised_lines', 'invalid_utf8']);
  assert.ok(v.warnings.every((w) => w.message.length > 0));
  assert.equal(v.warnings.find((w) => w.code === 'invalid_utf8').count, null);
  assert.equal(v.upload.unrecognisedLines, 2);
  assert.equal(v.upload.truncatedLines, 1);
  const d = view('mock-dmesg');
  assert.deepEqual(d.warnings, []);
  const cr = d.findings.find((f) => f.rule === 'controller_reset');
  assert.equal(cr.count, 2);
  assert.notDeepEqual(cr.firstSeen, cr.lastSeen);
});

test('truncationSummary: only when the backend truncated, with real totals', () => {
  assert.equal(truncationSummary(view('mock-dmesg')), null);
  const v = view('mock-large');
  assert.equal(v.entries.length, 60);
  assert.equal(truncationSummary(v), 'Showing 60 of 153 entries (errors and warnings first).');
  const big = normalizeResult({ total_entries: 14310, severity_counts: {}, findings: [], entries: new Array(2000).fill({ message: 'x', severity: 'INFO' }), entries_total: 14310, entries_truncated: true }, 'live');
  assert.equal(truncationSummary(big), 'Showing 2,000 of 14,310 entries (errors and warnings first).');
});

test('truncated entries still contain every error and warning (errors kept first)', () => {
  const r = raw('mock-large');
  const v = view('mock-large');
  const kept = (sev) => v.entries.filter((e) => e.severity === sev).length;
  assert.equal(kept('ERROR'), r.severity_counts.ERROR);
  assert.equal(kept('WARNING'), r.severity_counts.WARNING);
});

test('normalizeResult tolerates a minimal document and ignores unknown fields', () => {
  const v = normalizeResult({ total_entries: 0, severity_counts: {}, findings: [], entries: [], future_field: { x: 1 } }, 'live');
  assert.equal(v.total, 0);
  assert.deepEqual(v.severity, { ERROR: 0, WARNING: 0, INFO: 0 });
  assert.equal(v.generatedAt, null);
  assert.equal(v.redacted, null);
  assert.deepEqual(v.warnings, []);
  assert.equal(v.entriesTruncated, false);
  assert.equal(v.report.available, false);
});

test('entries get categories through their rule names', () => {
  const v = view('mock-dmesg');
  const hit = v.entries.find((e) => e.rules.length);
  assert.ok(hit && hit.category);
  assert.deepEqual(categoriesIn(v), [...new Set(v.findings.map((f) => f.category))].sort());
});

test('categoryLabel: known, unknown and empty slugs', () => {
  assert.equal(categoryLabel('hci'), 'HCI command failures');
  assert.equal(categoryLabel('my-new_area'), 'My new area');
  assert.equal(categoryLabel(null), '—');
});

test('filterEntries: severity, search and category', () => {
  const v = view('mock-dmesg');
  const errors = filterEntries(v.entries, { severities: new Set(['ERROR']) });
  assert.equal(errors.length, v.severity.ERROR);
  assert.ok(errors.every((e) => e.severity === 'ERROR'));
  const q = filterEntries(v.entries, { query: 'FIRMWARE' });
  assert.ok(q.length > 0 && q.every((e) => /firmware/i.test(`${e.message}${e.source}${e.timestamp}`)));
  assert.equal(filterEntries(v.entries, { query: 'zzzz-no-such-text' }).length, 0);
  const cat = categoriesIn(v)[0];
  const byCat = filterEntries(v.entries, { category: cat });
  assert.ok(byCat.length > 0 && byCat.every((e) => e.categories.includes(cat)));
  assert.ok(filterEntries(v.entries, { severities: ['WARNING'], query: 'bluetooth' }).every((e) => e.severity === 'WARNING'));
});

test('sortEntries: severity order, stable ties, direction, no mutation', () => {
  const v = view('mock-dmesg');
  const before = v.entries.map((e) => e.index);
  const asc = sortEntries(v.entries, 'severity', 'asc');
  const rank = { ERROR: 0, WARNING: 1, INFO: 2 };
  for (let i = 1; i < asc.length; i++) assert.ok(rank[asc[i - 1].severity] <= rank[asc[i].severity]);
  assert.equal(sortEntries(v.entries, 'severity', 'desc')[0].severity, 'INFO');
  assert.deepEqual(v.entries.map((e) => e.index), before);
  const errs = asc.filter((e) => e.severity === 'ERROR').map((e) => e.index);
  assert.deepEqual(errs, [...errs].sort((a, b) => a - b));
});

test('sortEntries by timestamp: ISO sorts by time, non-ISO keeps log order', () => {
  const v = view('mock-journal-json');
  const desc = sortEntries(v.entries, 'timestamp', 'desc').map((e) => parseIso(e.timestamp));
  for (let i = 1; i < desc.length; i++) assert.ok(desc[i - 1] >= desc[i]);
  const d = view('mock-dmesg'); // uptime stamps such as "3.512345" are not comparable as time
  assert.deepEqual(sortEntries(d.entries, 'timestamp', 'asc').map((e) => e.index), d.entries.map((e) => e.index));
});

test('parseIso: ISO-8601 only; other log timestamps stay text', () => {
  assert.equal(parseIso('2025-12-10T01:20:00+0000'), Date.parse('2025-12-10T01:20:00Z'));
  assert.equal(parseIso('2025-12-10T06:50:00+0530'), Date.parse('2025-12-10T01:20:00Z'));
  assert.equal(parseIso('2026-12-12T05:51:10Z'), Date.parse('2026-12-12T05:51:10Z'));
  assert.equal(parseIso('3.512345'), null);
  assert.equal(parseIso('Dec 09 06:40:01'), null);
  assert.equal(parseIso(null), null);
});

test('buildTimeline: ISO logs are bucketed and totals match; uptime logs are unsupported', () => {
  const sum = (a) => a.reduce((x, y) => x + y, 0);
  const j = view('mock-journal-json');
  const t = buildTimeline(j);
  assert.equal(t.supported, true);
  assert.equal(sum(t.series.ERROR) + sum(t.series.WARNING) + sum(t.series.INFO), j.entries.length);
  const l = view('mock-large'); // truncated, but its returned entries all carry ISO stamps
  const tl = buildTimeline(l);
  assert.equal(tl.supported, true);
  const untimed = l.entries.filter((e) => parseIso(e.timestamp) === null).length; // unrecognised lines have no timestamp
  assert.ok(untimed >= 1, 'fixture contains an entry without a timestamp');
  assert.equal(tl.skipped, untimed);
  assert.equal(sum(tl.series.ERROR) + sum(tl.series.WARNING) + sum(tl.series.INFO) + tl.skipped, l.entries.length);
  const d = buildTimeline(view('mock-dmesg'));
  assert.equal(d.supported, false);
  assert.match(d.reason, /ISO-8601/);
  assert.equal(buildTimeline(view('mock-journal')).supported, false); // "Dec 09 06:42:10" has no year or zone
});

test('categoryDistribution sums finding counts per category', () => {
  const v = view('mock-dmesg');
  assert.equal(categoryDistribution(v).reduce((s, r) => s + r.count, 0), v.occurrenceCount);
});

test('problemsBySource counts errors and warnings only, over the returned entries', () => {
  const v = view('mock-journal-json');
  const { rows } = problemsBySource(v);
  assert.equal(rows.reduce((s, r) => s + r.ERROR, 0), v.severity.ERROR);
  assert.equal(rows.reduce((s, r) => s + r.WARNING, 0), v.severity.WARNING);
});
