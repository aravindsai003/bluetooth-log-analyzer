// Compare tab logic (contract section 3.8): response checking, badges, error-to-slot mapping, query building,
// and the two API calls with a stubbed fetch. The real backend is covered by the LIVE-COMPARE browser group.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const store = () => {
  const m = new Map();
  return { getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)), removeItem: (k) => m.delete(k) };
};
globalThis.localStorage = store();
globalThis.sessionStorage = store();
const PAGE = 'http://127.0.0.1:8000';
globalThis.location = { search: '?mode=live&api=http://127.0.0.1:9000', origin: PAGE, href: `${PAGE}/` };

const model = await import('../../js/compare-model.js');
const api = await import('../../js/api.js');

const EXAMPLE = JSON.parse(readFileSync(new URL('../../mock/compare-response.json', import.meta.url), 'utf8'));
const clone = () => JSON.parse(JSON.stringify(EXAMPLE));
const A = 'c0ffee01c0ffee01c0ffee01c0ffee01';
const B = 'c0ffee02c0ffee02c0ffee02c0ffee02';
const json = (status, body, headers = {}) => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json', ...headers } });

test('the recorded example (docs/examples/compare-response.json) is accepted, problems in the API order', () => {
  const r = model.validateComparison(EXAMPLE);
  assert.equal(r.ok, true);
  assert.deepEqual(r.view.problems.map((p) => p.rule), EXAMPLE.problems.map((p) => p.rule));
  assert.equal(r.view.verdict.status, 'fail');
  assert.deepEqual(r.view.summary, EXAMPLE.summary);
  assert.equal(r.view.problems[0].baseline, null);
  assert.equal(r.view.problems[0].candidate.per1000, EXAMPLE.problems[0].candidate.per_1000);
});

test('the mock copy is byte-identical to the contract example', () => {
  const contract = readFileSync(new URL('../../../docs/examples/compare-response.json', import.meta.url), 'utf8');
  const mock = readFileSync(new URL('../../mock/compare-response.json', import.meta.url), 'utf8');
  assert.equal(mock, contract);
});

test('validateComparison refuses answers that break the contract', () => {
  for (const [name, mutate] of [
    ['verdict status', (d) => { d.verdict.status = 'maybe'; }],
    ['no verdict', (d) => { delete d.verdict; }],
    ['summary count', (d) => { d.summary.new = 'two'; }],
    ['problems not a list', (d) => { d.problems = {}; }],
    ['a problem without a rule', (d) => { delete d.problems[0].rule; }],
    ['unknown status', (d) => { d.problems[0].status = 'gone'; }],
    ['unknown trend', (d) => { d.problems[2].trend = 'sideways'; }],
    ['baseline gone', (d) => { delete d.baseline; }],
    ['negative count', (d) => { d.problems[2].baseline.count = -1; }],
  ]) {
    const d = clone();
    mutate(d);
    assert.equal(model.validateComparison(d).ok, false, name);
  }
  assert.equal(model.validateComparison(null).ok, false);
  assert.equal(model.validateComparison([]).ok, false);
});

test('nulls the contract allows: trend, baseline, candidate, unmatched_errors, empty problems', () => {
  const d = clone();
  d.problems = [];
  d.unmatched_errors = null;
  d.categories = [];
  d.warnings = [];
  const r = model.validateComparison(d);
  assert.equal(r.ok, true);
  assert.equal(r.view.problems.length, 0);
  assert.equal(r.view.unmatched, null);
  assert.equal(model.unmatchedText(r.view.unmatched?.baseline), 'unknown'); // never shown as 0
  assert.equal(model.unmatchedText(null), 'unknown');
  assert.equal(model.unmatchedText(0), '0');
  const e = clone();
  e.unmatched_errors = { baseline: null, candidate: 3 };
  assert.deepEqual(model.validateComparison(e).view.unmatched, { baseline: null, candidate: 3 });
});

test('problemBadge: new, fixed, and trend for problems in both builds', () => {
  assert.equal(model.problemBadge({ status: 'new', trend: null }).key, 'new');
  assert.equal(model.problemBadge({ status: 'fixed', trend: null }).key, 'fixed');
  assert.equal(model.problemBadge({ status: 'still_present', trend: 'worse' }).key, 'worse');
  assert.equal(model.problemBadge({ status: 'still_present', trend: 'better' }).key, 'better');
  assert.equal(model.problemBadge({ status: 'still_present', trend: 'same' }).key, 'same');
  assert.equal(model.problemBadge({ status: 'still_present', trend: null }).label, 'Still present');
});

test('exampleProblems: only new or worse problems, which have candidate lines', () => {
  const view = model.validateComparison(EXAMPLE).view;
  assert.deepEqual(model.exampleProblems(view).map((p) => p.rule), ['connection_refused', 'pairing_problem', 'hci_command_timeout']);
});

test('counts and differences are formatted with their rate and sign', () => {
  assert.equal(model.countWithRate(null), 'not present');
  assert.equal(model.countWithRate({ count: 5, per1000: 277.78 }), '5 (277.78 per 1,000)');
  assert.equal(model.countWithRate({ count: 5, per1000: null }), '5');
  assert.equal(model.formatDelta(3), '+3');
  assert.equal(model.formatDelta(-2), '-2');
  assert.equal(model.formatDelta(0), '0');
  assert.equal(model.formatDelta(null), '—');
});

test('slotProblem: a 400 or 404 with details.field names the upload to redo', () => {
  const err = (status, field) => Object.assign(new api.ApiError('http', 'text', { status, code: status === 404 ? 'not_found' : 'invalid_request', details: field ? { field } : {} }));
  const b404 = model.slotProblem(err(404, 'baseline'));
  assert.equal(b404.slot, 'baseline');
  assert.match(b404.text, /baseline \(older build\) analysis no longer exists/);
  assert.match(b404.text, /Upload the baseline log again/);
  const c400 = model.slotProblem(err(400, 'candidate'));
  assert.equal(c400.slot, 'candidate');
  assert.match(c400.text, /candidate \(newer build\)/);
  assert.equal(model.slotProblem(err(404, undefined)), null);
  assert.equal(model.slotProblem(err(404, 'other')), null);
  assert.equal(model.slotProblem(err(500, 'baseline')), null);
  assert.equal(model.slotProblem(new Error('x')), null);
});

test('compareQuery sends labels only when typed, trimmed and cut to 60; isCompareReportUrl follows only our endpoint', () => {
  assert.equal(model.compareQuery({ baseline: A, candidate: B }), `baseline=${A}&candidate=${B}`);
  const q = new URLSearchParams(model.compareQuery({ baseline: A, candidate: B, baselineLabel: '  Build   41 ', candidateLabel: 'x'.repeat(80) }));
  assert.equal(q.get('baseline_label'), 'Build 41');
  assert.equal(q.get('candidate_label').length, 60);
  assert.equal(new URLSearchParams(model.compareQuery({ baseline: A, candidate: B, baselineLabel: '   ' })).has('baseline_label'), false);
  assert.equal(model.isCompareReportUrl(EXAMPLE.report.url), true);
  for (const bad of ['https://evil.example/api/compare/report?baseline=' + A, '/api/results/' + A + '/report', '/api/compare/report?baseline=x&candidate=' + B, `/api/compare/report?baseline=${A}&candidate=${B}<script>`, null, 42]) {
    assert.equal(model.isCompareReportUrl(bad), false, String(bad));
  }
});

test('compareBuilds (live): sends GET /api/compare with both ids and the typed labels, returns the checked view', async () => {
  const urls = [];
  globalThis.fetch = async (url, init) => {
    urls.push([String(url), init.method, init.headers]);
    return json(200, EXAMPLE);
  };
  const { origin, view } = await api.compareBuilds({ baseline: A, candidate: B, baselineLabel: 'Build 41', candidateLabel: '' });
  assert.equal(origin, 'live');
  assert.equal(view.verdict.status, 'fail');
  assert.equal(urls.length, 1);
  assert.equal(urls[0][1], 'GET');
  const u = new URL(urls[0][0]);
  assert.equal(u.pathname, '/api/compare');
  assert.equal(u.searchParams.get('baseline'), A);
  assert.equal(u.searchParams.get('baseline_label'), 'Build 41');
  assert.equal(u.searchParams.has('candidate_label'), false);
});

test('compareBuilds: an id that is not 32 hex characters is never sent; an answer that breaks the contract is invalid_response', async () => {
  let calls = 0;
  globalThis.fetch = async () => { calls += 1; return json(200, EXAMPLE); };
  await assert.rejects(() => api.compareBuilds({ baseline: 'nope', candidate: B }), (e) => e.name === 'ApiError' && e.kind === 'bad_request');
  assert.equal(calls, 0);
  globalThis.fetch = async () => json(200, { ...clone(), verdict: { status: 'maybe' } });
  await assert.rejects(() => api.compareBuilds({ baseline: A, candidate: B }), (e) => e.kind === 'invalid_response');
});

test('compareBuilds: the backend 404 with a field keeps details.field for the page', async () => {
  globalThis.fetch = async () => json(404, { error: { code: 'not_found', message: 'gone', details: { field: 'baseline' } } });
  await assert.rejects(() => api.compareBuilds({ baseline: A, candidate: B }), (e) => e.status === 404 && e.details.field === 'baseline' && model.slotProblem(e)?.slot === 'baseline');
});

test('getCompareReport (live): follows report.url, takes the file name from Content-Disposition, refuses a foreign url by rebuilding it', async () => {
  const seen = [];
  globalThis.fetch = async (url) => {
    seen.push(String(url));
    return new Response('# Bluetooth regression comparison\n', { status: 200, headers: { 'content-type': 'text/markdown', 'content-disposition': 'attachment; filename="bluetooth-compare-x.md"' } });
  };
  const view = model.validateComparison(EXAMPLE).view;
  const got = await api.getCompareReport(view);
  assert.equal(got.filename, 'bluetooth-compare-x.md');
  assert.ok(got.text.startsWith('# Bluetooth regression comparison'));
  assert.equal(seen[0], `http://127.0.0.1:9000${EXAMPLE.report.url}`);
  const hostile = model.validateComparison({ ...clone(), report: { available: true, filename: 'r.md', url: 'https://evil.example/steal' } }).view;
  await api.getCompareReport(hostile);
  assert.ok(seen[1].startsWith('http://127.0.0.1:9000/api/compare/report?'), seen[1]);
  assert.ok(!seen[1].includes('evil'));
});

test('the kernel version of each build is carried to the page; a missing or odd value becomes null', () => {
  const ok = model.validateComparison(EXAMPLE);
  assert.equal(ok.view.baseline.kernelVersion, EXAMPLE.baseline.kernel_version);
  assert.equal(ok.view.candidate.kernelVersion, EXAMPLE.candidate.kernel_version);

  const without = structuredClone(EXAMPLE);
  delete without.baseline.kernel_version;
  without.candidate.kernel_version = '6.1 <img src=x onerror=alert(1)>';
  const r = model.validateComparison(without);
  assert.equal(r.ok, true);
  assert.equal(r.view.baseline.kernelVersion, null);
  assert.equal(r.view.candidate.kernelVersion, null);
});
