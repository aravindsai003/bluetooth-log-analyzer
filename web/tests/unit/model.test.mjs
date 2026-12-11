// MOCK-DATA unit tests: pure logic against bundled fixtures. No backend involved.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import {
  normalizeResult, filterEntries, sortEntries, buildTimeline, parseIso,
  categoryDistribution, problemsBySource, categoriesIn, categoryLabel,
} from '../../js/model.js';

const dir = path.dirname(fileURLToPath(import.meta.url));
const load = (name) => JSON.parse(readFileSync(path.join(dir, '../../mock', name), 'utf8'));
const journal = () => normalizeResult(load('mock-journal-json.json'), 'mock', 'mock-journal-json');
const dmesg = () => normalizeResult(load('mock-dmesg.json'), 'mock', 'mock-dmesg');
const legacy = () => normalizeResult(load('mock-legacy-shape.json'), 'mock', 'mock-legacy-shape');

test('normalizeResult: counts and findings come straight from the document', () => {
  const v = journal();
  assert.equal(v.total, 7);
  assert.deepEqual(v.severity, { ERROR: 2, WARNING: 1, INFO: 4 });
  assert.equal(v.issueCount, 3);
  assert.equal(v.occurrenceCount, v.findings.reduce((s, f) => s + f.count, 0));
  assert.equal(v.entries.length, 7);
  assert.equal(v.entriesComplete, true);
  assert.equal(v.origin, 'mock');
});

test('normalizeResult: legacy shape (no entries) falls back to first_errors and says so', () => {
  const v = legacy();
  assert.equal(v.entriesComplete, false);
  assert.equal(v.entries.length, load('mock-legacy-shape.json').first_errors.length);
  assert.ok(v.entries.every((e) => e.severity === 'ERROR'));
  assert.equal(problemsBySource(v).supported, false);
  assert.equal(buildTimeline(v).supported, false);
});

test('normalizeResult: tolerates missing optional fields without inventing values', () => {
  const v = normalizeResult({ total_entries: 0, severity_counts: {}, findings: [] }, 'live', 'abc');
  assert.equal(v.total, 0);
  assert.deepEqual(v.severity, { ERROR: 0, WARNING: 0, INFO: 0 });
  assert.equal(v.generatedAt, null);
  assert.equal(v.redacted, null);
  assert.equal(v.entries.length, 0);
  assert.equal(v.findings.length, 0);
});

test('entries get categories through their rule names', () => {
  const v = dmesg();
  const hit = v.entries.find((e) => e.rules.length);
  assert.ok(hit, 'fixture has at least one entry matching a rule');
  assert.ok(hit.category);
  assert.deepEqual(categoriesIn(v), [...new Set(v.findings.map((f) => f.category))].sort());
});

test('categoryLabel: known, unknown and empty slugs', () => {
  assert.equal(categoryLabel('hci'), 'HCI command failures');
  assert.equal(categoryLabel('my-new_area'), 'My new area');
  assert.equal(categoryLabel(null), '—');
});

test('filterEntries: severity, search and category', () => {
  const v = dmesg();
  const errors = filterEntries(v.entries, { severities: new Set(['ERROR']) });
  assert.ok(errors.length > 0 && errors.every((e) => e.severity === 'ERROR'));
  assert.equal(errors.length, v.severity.ERROR);

  const q = filterEntries(v.entries, { query: 'FIRMWARE' }); // case-insensitive
  assert.ok(q.length > 0 && q.every((e) => /firmware/i.test(`${e.message}${e.source}${e.timestamp}`)));

  assert.equal(filterEntries(v.entries, { query: 'zzzz-no-such-text' }).length, 0);

  const cat = categoriesIn(v)[0];
  const byCat = filterEntries(v.entries, { category: cat });
  assert.ok(byCat.length > 0 && byCat.every((e) => e.categories.includes(cat)));

  const combined = filterEntries(v.entries, { severities: ['WARNING'], query: 'bluetooth' });
  assert.ok(combined.every((e) => e.severity === 'WARNING'));
});

test('sortEntries: severity order, stable ties, direction, no mutation', () => {
  const v = dmesg();
  const before = v.entries.map((e) => e.index);
  const asc = sortEntries(v.entries, 'severity', 'asc');
  const rank = { ERROR: 0, WARNING: 1, INFO: 2 };
  for (let i = 1; i < asc.length; i++) assert.ok(rank[asc[i - 1].severity] <= rank[asc[i].severity]);
  const desc = sortEntries(v.entries, 'severity', 'desc');
  assert.equal(desc[0].severity, 'INFO');
  assert.deepEqual(v.entries.map((e) => e.index), before, 'input array untouched');
  // ties keep log order
  const errs = asc.filter((e) => e.severity === 'ERROR').map((e) => e.index);
  assert.deepEqual(errs, [...errs].sort((a, b) => a - b));
});

test('sortEntries by timestamp: ISO sorts by time, non-ISO keeps log order', () => {
  const v = journal();
  const desc = sortEntries(v.entries, 'timestamp', 'desc').map((e) => parseIso(e.timestamp));
  for (let i = 1; i < desc.length; i++) assert.ok(desc[i - 1] >= desc[i]);
  const d = dmesg(); // uptime stamps like "3.512345": not comparable as time
  assert.deepEqual(sortEntries(d.entries, 'timestamp', 'asc').map((e) => e.index), d.entries.map((e) => e.index));
});

test('parseIso: accepts +0000 style offsets, rejects non-ISO', () => {
  assert.equal(parseIso('2025-12-10T01:20:00+0000'), Date.parse('2025-12-10T01:20:00Z'));
  assert.equal(parseIso('2025-12-10T06:50:00+0530'), Date.parse('2025-12-10T01:20:00Z'));
  assert.equal(parseIso('3.512345'), null);
  assert.equal(parseIso('Dec 09 06:40:01'), null);
  assert.equal(parseIso(null), null);
});

test('buildTimeline: ISO logs are bucketed and totals match; uptime/syslog logs are unsupported', () => {
  const t = buildTimeline(journal());
  assert.equal(t.supported, true);
  const sum = (a) => a.reduce((x, y) => x + y, 0);
  assert.equal(sum(t.series.ERROR) + sum(t.series.WARNING) + sum(t.series.INFO), 7);
  assert.equal(t.labels.length, t.series.ERROR.length);
  const d = buildTimeline(dmesg());
  assert.equal(d.supported, false);
  assert.match(d.reason, /ISO-8601/);
});

test('categoryDistribution sums finding counts per category', () => {
  const v = dmesg();
  const rows = categoryDistribution(v);
  assert.equal(rows.reduce((s, r) => s + r.count, 0), v.occurrenceCount);
});

test('problemsBySource counts errors and warnings only', () => {
  const v = journal();
  const { supported, rows } = problemsBySource(v);
  assert.equal(supported, true);
  assert.equal(rows.reduce((s, r) => s + r.ERROR, 0), v.severity.ERROR);
  assert.equal(rows.reduce((s, r) => s + r.WARNING, 0), v.severity.WARNING);
});
