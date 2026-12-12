// STUBBED-FETCH unit tests of api.js and upload validation. No real backend involved.
import test, { mock } from 'node:test';
import assert from 'node:assert/strict';

globalThis.location = { search: '?mode=live&api=http://backend.test:9000' };
const { analyze, getResults, getReport, health, validateResults, pickMockId, ApiError } = await import('../../js/api.js');
const { validateFile } = await import('../../js/upload.js');

const json = (status, body) => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
const stubFetch = (fn) => { globalThis.fetch = fn; };
const logFile = (name = 'x.log', body = 'Bluetooth: hci0: error') => new File([body], name);

test('health: ok, wrong body, http error, network error', async () => {
  stubFetch(async (url) => { assert.equal(url, 'http://backend.test:9000/api/health'); return json(200, { status: 'ok' }); });
  assert.deepEqual(await health(), { origin: 'live', ok: true });

  stubFetch(async () => json(200, { status: 'degraded' }));
  await assert.rejects(health(), (e) => e instanceof ApiError && e.kind === 'invalid_response');

  stubFetch(async () => json(503, { error: { message: 'starting up' } }));
  await assert.rejects(health(), (e) => e.kind === 'http' && e.status === 503 && /starting up/.test(e.message));

  stubFetch(async () => { throw new TypeError('fetch failed'); });
  await assert.rejects(health(), (e) => e.kind === 'network');
});

test('analyze: sends multipart with the real file and redact flag', async () => {
  let seen;
  stubFetch(async (url, init) => { seen = { url, init }; return json(200, { analysis_id: 'abc123' }); });
  const res = await analyze(logFile('my.log', 'hello'), { redact: false });
  assert.deepEqual(res, { origin: 'live', analysisId: 'abc123' });
  assert.equal(seen.url, 'http://backend.test:9000/api/analyze');
  assert.equal(seen.init.method, 'POST');
  assert.ok(seen.init.body instanceof FormData);
  const sent = seen.init.body.get('file');
  assert.equal(sent.name, 'my.log');
  assert.equal(await sent.text(), 'hello');
  assert.equal(seen.init.body.get('redact'), 'false');
  assert.equal(seen.init.headers, undefined, 'must not set Content-Type manually (boundary)');
});

test('analyze: rejects responses without analysis_id and non-JSON bodies', async () => {
  stubFetch(async () => json(200, { id: 1 }));
  await assert.rejects(analyze(logFile()), (e) => e.kind === 'invalid_response');
  stubFetch(async () => new Response('<html>oops</html>', { status: 200 }));
  await assert.rejects(analyze(logFile()), (e) => e.kind === 'invalid_response');
  await assert.rejects(analyze(null), (e) => e.kind === 'bad_request');
});

test('analyze: HTTP errors surface the backend message, plain-text bodies too', async () => {
  stubFetch(async () => json(413, { error: { code: 'file_too_large', message: 'The limit is 10 MB.' } }));
  await assert.rejects(analyze(logFile()), (e) => e.kind === 'http' && e.status === 413 && /limit is 10 MB/.test(e.message));
  stubFetch(async () => new Response('Internal Server Error', { status: 500, statusText: 'Internal Server Error' }));
  await assert.rejects(analyze(logFile()), (e) => e.status === 500 && /Internal Server Error/.test(e.message));
});

test('analyze: times out via AbortController', async () => {
  mock.timers.enable({ apis: ['setTimeout'] });
  try {
    stubFetch((url, init) => new Promise((_, reject) => {
      init.signal.addEventListener('abort', () => reject(Object.assign(new Error('aborted'), { name: 'AbortError' })));
    }));
    const pending = analyze(logFile());
    const caught = assert.rejects(pending, (e) => e.kind === 'timeout');
    mock.timers.tick(121_000);
    await caught;
  } finally {
    mock.timers.reset();
  }
});

test('getResults: validates required fields and encodes the id', async () => {
  let url;
  stubFetch(async (u) => { url = u; return json(200, { total_entries: 1, severity_counts: {}, findings: [] }); });
  const { origin, raw } = await getResults('a/b c');
  assert.equal(origin, 'live');
  assert.equal(raw.total_entries, 1);
  assert.equal(url, 'http://backend.test:9000/api/results/a%2Fb%20c');

  stubFetch(async () => json(200, { hello: 'world' }));
  await assert.rejects(getResults('x'), (e) => e.kind === 'invalid_response' && /total_entries/.test(e.message));
  stubFetch(async () => json(404, { error: { message: 'No analysis' } }));
  await assert.rejects(getResults('x'), (e) => e.status === 404);
});

test('getReport: returns text, rejects empty report', async () => {
  let url;
  stubFetch(async (u) => { url = u; return new Response('# Report\n', { status: 200, headers: { 'content-type': 'text/markdown' } }); });
  const { text, origin } = await getReport('abc');
  assert.equal(text, '# Report\n');
  assert.equal(origin, 'live');
  assert.equal(url, 'http://backend.test:9000/api/results/abc/report');
  stubFetch(async () => new Response('  \n', { status: 200 }));
  await assert.rejects(getReport('abc'), (e) => e.kind === 'invalid_response');
});

test('validateResults and pickMockId', () => {
  assert.deepEqual(validateResults({ total_entries: 1, severity_counts: {}, findings: [] }), []);
  assert.equal(validateResults([]).length, 1);
  assert.equal(validateResults({}).length, 3);
  assert.equal(pickMockId('journal.json'), 'mock-journal-json');
  assert.equal(pickMockId('journal_json_sample.log'), 'mock-journal-json');
  assert.equal(pickMockId('DMESG-dump.log'), 'mock-dmesg');
  assert.equal(pickMockId('whatever.txt'), 'mock-legacy-shape');
});

test('validateFile: type, size, empty', () => {
  const big = { name: 'a.log', size: 11 * 1024 * 1024 };
  assert.equal(validateFile({ name: 'a.log', size: 10 }).ok, true);
  assert.equal(validateFile({ name: 'A.LOG', size: 10 }).ok, true);
  assert.match(validateFile({ name: 'a.exe', size: 10 }).error, /Unsupported file type “.exe”/);
  assert.match(validateFile({ name: 'noext', size: 10 }).error, /no extension/);
  assert.match(validateFile({ name: 'a.log', size: 0 }).error, /empty/);
  assert.match(validateFile(big).error, /limit is 10\.0 MB/);
  assert.equal(validateFile({ name: 'a.log', size: 10 * 1024 * 1024 }).ok, true);
  assert.equal(validateFile(null).ok, false);
});
