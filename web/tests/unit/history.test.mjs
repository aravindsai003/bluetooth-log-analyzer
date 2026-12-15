// STUBBED-FETCH unit tests of the history API calls (list and delete) in live mode, plus
// the pure helpers historyRow and pageInfo. No real backend involved: the bodies follow the
// shapes agreed with the backend owner (GET /api/results, DELETE /api/results/{id}).
// The real backend is exercised by the [LIVE-BACKEND] browser tests.
import test from 'node:test';
import assert from 'node:assert/strict';

globalThis.location = { search: '?mode=live&api=http://backend.test:9000' };
const { listResults, deleteResult, historyProblems, ApiError, HISTORY_PAGE_SIZE, HISTORY_UNAVAILABLE_MESSAGE, ALREADY_GONE_MESSAGE } = await import('../../js/api.js');
const { historyRow, pageInfo, durationText } = await import('../../js/model.js');
const { describeError } = await import('../../js/ui.js');

const ID = '0123456789abcdef0123456789abcdef';
const ID2 = 'fedcba9876543210fedcba9876543210';
const json = (status, body) => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
const envelope = (status, code, message, details = {}) => json(status, { error: { code, message, details } });
const stubFetch = (fn) => { globalThis.fetch = fn; };

const item = (id = ID, extra = {}) => ({
  analysis_id: id,
  source: 'boot.log',
  generated_at: '2026-12-15T05:00:00Z',
  expires_at: '2026-12-15T06:00:00Z',
  redacted: true,
  total_entries: 12,
  severity_counts: { ERROR: 3, WARNING: 2, INFO: 7 },
  finding_count: 4,
  report: { available: true, filename: `bluetooth-report-${id.slice(0, 8)}.md`, url: `/api/results/${id}/report` },
  ...extra,
});
const page = (items, extra = {}) => ({ items, total: items.length, limit: 50, offset: 0, ...extra });

test('listResults: requests limit and offset (defaults 50 and 0) and returns the page', async () => {
  const urls = [];
  stubFetch(async (url, init) => { urls.push([url, init.method]); return json(200, page([item(), item(ID2)])); });
  const res = await listResults();
  assert.deepEqual(urls[0], ['http://backend.test:9000/api/results?limit=50&offset=0', 'GET']);
  assert.equal(HISTORY_PAGE_SIZE, 50);
  assert.equal(res.origin, 'live');
  assert.equal(res.items.length, 2);
  assert.deepEqual([res.total, res.limit, res.offset], [2, 50, 0]);

  stubFetch(async (url) => { urls.push(url); return json(200, page([item()], { total: 120, limit: 10, offset: 30 })); });
  const second = await listResults({ limit: 10, offset: 30 });
  assert.equal(urls.at(-1), 'http://backend.test:9000/api/results?limit=10&offset=30');
  assert.deepEqual([second.total, second.limit, second.offset], [120, 10, 30]);
});

test('listResults: an empty history is valid; expires_at may be null', async () => {
  stubFetch(async () => json(200, page([])));
  const res = await listResults();
  assert.deepEqual(res.items, []);
  assert.equal(res.total, 0);

  stubFetch(async () => json(200, page([item(ID, { expires_at: null })])));
  assert.equal((await listResults()).items[0].expires_at, null);
});

test('listResults: bad paging never reaches the network', async () => {
  let called = false;
  stubFetch(async () => { called = true; return json(200, page([])); });
  for (const bad of [{ limit: 0 }, { limit: -5 }, { limit: 2.5 }, { offset: -1 }, { offset: 1.5 }, { limit: '50' }]) {
    await assert.rejects(listResults(bad), (e) => e instanceof ApiError && e.kind === 'bad_request', JSON.stringify(bad));
  }
  assert.equal(called, false);
});

test('listResults: malformed bodies are rejected with the missing field named', async () => {
  const cases = [
    [{}, /items/],
    [{ items: [], limit: 50, offset: 0 }, /total/],
    [{ items: [], total: 0, offset: 0 }, /limit/],
    [{ items: [], total: 0, limit: 50 }, /offset/],
    [{ items: 'nope', total: 0, limit: 50, offset: 0 }, /items/],
    [page([{ ...item(), analysis_id: '../x' }]), /items\[0\].*analysis_id/],
    [page([{ ...item(), source: 3 }]), /source/],
    [page([{ ...item(), redacted: 'yes' }]), /redacted/],
    [page([{ ...item(), severity_counts: { ERROR: 1 } }]), /severity_counts/],
    [page([{ ...item(), finding_count: null }]), /finding_count/],
    [page([{ ...item(), report: null }]), /report/],
    [page([{ ...item(), expires_at: 123 }]), /expires_at/],
  ];
  for (const [body, pattern] of cases) {
    stubFetch(async () => json(200, body));
    await assert.rejects(listResults(), (e) => e.kind === 'invalid_response' && pattern.test(e.message), JSON.stringify(body).slice(0, 60));
  }
  stubFetch(async () => new Response('<html>proxy</html>', { status: 200 }));
  await assert.rejects(listResults(), (e) => e.kind === 'invalid_response');
  assert.deepEqual(historyProblems(page([item()])), []);
});

test('listResults: errors keep the backend message; a backend without history says so', async () => {
  stubFetch(async () => envelope(500, 'internal_error', 'An unexpected error occurred.'));
  await assert.rejects(listResults(), (e) => e.kind === 'http' && e.status === 500 && e.code === 'internal_error' && e.message === 'An unexpected error occurred.');

  for (const status of [404, 405]) {
    stubFetch(async () => new Response('{"detail":"Not Found"}', { status }));
    await assert.rejects(listResults(), (e) => e.code === 'history_unavailable' && e.status === status && e.message === HISTORY_UNAVAILABLE_MESSAGE);
  }
  stubFetch(async () => envelope(404, 'not_found', 'gone'));
  const error = await listResults().catch((e) => e);
  assert.equal(error.code, 'history_unavailable');
  assert.equal(describeError(error).title, 'History is not available');

  stubFetch(async () => { throw new TypeError('fetch failed'); });
  await assert.rejects(listResults(), (e) => e.kind === 'network');
});

test('deleteResult: DELETE /api/results/{id}; HTTP 204 is the only success', async () => {
  let seen;
  stubFetch(async (url, init) => { seen = [url, init.method, init.body]; return new Response(null, { status: 204 }); });
  const res = await deleteResult(ID);
  assert.deepEqual(res, { origin: 'live', simulated: false });
  assert.deepEqual(seen, [`http://backend.test:9000/api/results/${ID}`, 'DELETE', undefined]);

  stubFetch(async () => json(200, { deleted: true }));
  await assert.rejects(deleteResult(ID), (e) => e.kind === 'invalid_response' && /204/.test(e.message));
});

test('deleteResult: 404 means already deleted or expired; other errors keep the backend message', async () => {
  stubFetch(async () => envelope(404, 'not_found', 'No analysis with this ID exists.'));
  await assert.rejects(deleteResult(ID), (e) => e.status === 404 && e.code === 'not_found' && e.message === ALREADY_GONE_MESSAGE);
  stubFetch(async () => new Response('{"detail":"Not Found"}', { status: 404 }));
  await assert.rejects(deleteResult(ID), (e) => e.status === 404 && e.code === 'not_found');

  stubFetch(async () => envelope(405, 'method_not_allowed', 'This endpoint does not accept that method.'));
  await assert.rejects(deleteResult(ID), (e) => e.status === 405 && e.code === 'method_not_allowed' && /does not accept/.test(e.message));
  stubFetch(async () => envelope(500, 'internal_error', 'An unexpected error occurred.'));
  await assert.rejects(deleteResult(ID), (e) => e.status === 500 && e.message === 'An unexpected error occurred.');
  stubFetch(async () => { throw new TypeError('fetch failed'); });
  await assert.rejects(deleteResult(ID), (e) => e.kind === 'network');
});

test('deleteResult: a malformed id never reaches the network', async () => {
  let called = false;
  stubFetch(async () => { called = true; return new Response(null, { status: 204 }); });
  for (const bad of ['', '../etc/passwd', ID.toUpperCase(), `${ID}0`, undefined]) {
    await assert.rejects(deleteResult(bad), (e) => e.status === 404 && e.code === 'not_found');
  }
  assert.equal(called, false);
});

test('historyRow maps only agreed fields to a flat row', () => {
  const row = historyRow(item());
  assert.deepEqual(row, {
    id: ID, source: 'boot.log', generatedAt: '2026-12-15T05:00:00Z', expiresAt: '2026-12-15T06:00:00Z', redacted: true,
    total: 12, errors: 3, warnings: 2, findings: 4,
    report: { available: true, filename: `bluetooth-report-${ID.slice(0, 8)}.md`, url: `/api/results/${ID}/report` },
  });
  const bare = historyRow(item(ID, { expires_at: null, redacted: false, report: { available: false } }));
  assert.equal(bare.expiresAt, null);
  assert.equal(bare.redacted, false);
  assert.deepEqual(bare.report, { available: false, filename: null, url: null });
});

test('pageInfo: ranges, neighbours and the last page', () => {
  assert.deepEqual(pageInfo({ total: 0, limit: 50, offset: 0 }), { from: 0, to: 0, total: 0, hasPrev: false, hasNext: false, prevOffset: 0, nextOffset: 50, lastOffset: 0 });
  assert.deepEqual(pageInfo({ total: 120, limit: 50, offset: 0 }), { from: 1, to: 50, total: 120, hasPrev: false, hasNext: true, prevOffset: 0, nextOffset: 50, lastOffset: 100 });
  const middle = pageInfo({ total: 120, limit: 50, offset: 50 });
  assert.deepEqual([middle.from, middle.to, middle.hasPrev, middle.hasNext, middle.prevOffset, middle.nextOffset], [51, 100, true, true, 0, 100]);
  const last = pageInfo({ total: 120, limit: 50, offset: 100 });
  assert.deepEqual([last.from, last.to, last.hasNext], [101, 120, false]);
  assert.equal(pageInfo({ total: 100, limit: 50, offset: 100 }).lastOffset, 50, 'an exact multiple has no empty last page');
  assert.equal(pageInfo({ total: 3, limit: 50, offset: 50 }).from, 0, 'an offset past the end shows nothing');
});

test('durationText: minutes, hours or days, and nothing for unusable values', () => {
  assert.equal(durationText(3600), '60 minutes');
  assert.equal(durationText(60), '1 minute');
  assert.equal(durationText(7200), '2 hours');
  assert.equal(durationText(86400), '24 hours');
  assert.equal(durationText(30 * 86400), '30 days');
  assert.equal(durationText(172800), '2 days');
  for (const bad of [0, -5, NaN, null, undefined, 'x']) assert.equal(durationText(bad), null, String(bad));
});
