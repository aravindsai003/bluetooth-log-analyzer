// STUBBED-FETCH unit tests of api.js and upload validation. No real backend involved.
// Response bodies copy the shapes in docs/api-contract.md.
import test, { mock } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

globalThis.location = { search: '?mode=live&api=http://127.0.0.1:9000' };
const api = await import('../../js/api.js');
const { analyze, getResults, getReport, health, validateResults, pickMockName, filenameFromDisposition, ApiError, EXPIRED_MESSAGE } = api;
const { validateFile } = await import('../../js/upload.js');
const { describeError } = await import('../../js/ui.js').catch(() => ({}));

const dir = path.dirname(fileURLToPath(import.meta.url));
const fixture = (name) => JSON.parse(readFileSync(path.join(dir, '../../mock', `${name}.json`), 'utf8'));
const ID = '0123456789abcdef0123456789abcdef';

const json = (status, body, headers = {}) => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json', ...headers } });
const envelope = (status, code, message, details = {}) => json(status, { error: { code, message, details } });
const stubFetch = (fn) => { globalThis.fetch = fn; };
const logFile = (name = 'x.log', body = 'Bluetooth: hci0: error') => new File([body], name);
const result = () => ({ ...fixture('mock-dmesg'), analysis_id: ID });

test('health: reads limits; rejects wrong body; maps http and network errors', async () => {
  stubFetch(async (url) => {
    assert.equal(url, 'http://127.0.0.1:9000/api/health');
    return json(200, { status: 'ok', version: '1.0', rule_count: 9, limits: { max_upload_bytes: 1048576, max_result_entries: 2000, result_ttl_seconds: 3600, max_line_length: 4096, max_stored_results: 100 } });
  });
  assert.deepEqual(await health(), { origin: 'live', limits: { maxUploadBytes: 1048576, maxResultEntries: 2000, resultTtlSeconds: 3600 } });

  stubFetch(async () => json(200, { status: 'ok' }));
  assert.deepEqual((await health()).limits, { maxUploadBytes: null, maxResultEntries: null, resultTtlSeconds: null });

  stubFetch(async () => json(200, { status: 'degraded' }));
  await assert.rejects(health(), (e) => e instanceof ApiError && e.kind === 'invalid_response');
  stubFetch(async () => envelope(500, 'internal_error', 'An unexpected error occurred.'));
  await assert.rejects(health(), (e) => e.kind === 'http' && e.status === 500 && e.code === 'internal_error');
  stubFetch(async () => { throw new TypeError('fetch failed'); });
  await assert.rejects(health(), (e) => e.kind === 'network');
});

test('analyze: sends multipart with the real file and redact flag, returns the 201 result directly', async () => {
  let seen;
  stubFetch(async (url, init) => { seen = { url, init }; return json(201, result(), { location: `/api/results/${ID}` }); });
  const res = await analyze(logFile('my.log', 'hello'), { redact: false });
  assert.equal(res.origin, 'live');
  assert.equal(res.raw.analysis_id, ID);
  assert.equal(seen.url, 'http://127.0.0.1:9000/api/analyze');
  assert.equal(seen.init.method, 'POST');
  assert.ok(seen.init.body instanceof FormData);
  const sent = seen.init.body.get('file');
  assert.equal(sent.name, 'my.log');
  assert.equal(await sent.text(), 'hello');
  assert.equal(seen.init.body.get('redact'), 'false');
  assert.equal(seen.init.headers, undefined, 'must not set Content-Type manually (boundary)');

  stubFetch(async (url, init) => { seen = init; return json(201, result()); });
  await analyze(logFile());
  assert.equal(seen.body.get('redact'), 'true', 'masking is on by default');
});

test('analyze: rejects incomplete or non-JSON success bodies', async () => {
  stubFetch(async () => json(201, { analysis_id: ID }));
  await assert.rejects(analyze(logFile()), (e) => e.kind === 'invalid_response' && /total_entries/.test(e.message));
  stubFetch(async () => json(201, { ...result(), analysis_id: 'not-an-id' }));
  await assert.rejects(analyze(logFile()), (e) => e.kind === 'invalid_response' && /analysis_id/.test(e.message));
  stubFetch(async () => new Response('<html>oops</html>', { status: 201 }));
  await assert.rejects(analyze(logFile()), (e) => e.kind === 'invalid_response' && /not valid JSON/.test(e.message));
  await assert.rejects(analyze(null), (e) => e.kind === 'bad_request');
});

test('analyze: every documented error code is surfaced with its message, code and details', async () => {
  const cases = [
    [400, 'missing_file', "No log file was received. Send it as multipart/form-data in a field named 'file'.", {}],
    [400, 'empty_file', 'The file is empty.', {}],
    [400, 'invalid_request', 'The request could not be understood.', {}],
    [413, 'file_too_large', 'The file is larger than the 5242880 byte limit.', { max_bytes: 5242880, received_bytes: null }],
    [415, 'unsupported_file_content', 'The file looks binary (it contains NUL bytes).', {}],
    [500, 'internal_error', 'An unexpected error occurred. The analysis was not completed.', {}],
  ];
  for (const [status, code, message, details] of cases) {
    stubFetch(async () => envelope(status, code, message, details));
    await assert.rejects(analyze(logFile()), (e) => e.kind === 'http' && e.status === status && e.code === code && e.message === message && JSON.stringify(e.details) === JSON.stringify(details), code);
  }
  stubFetch(async () => new Response('Bad Gateway', { status: 502, statusText: 'Bad Gateway' }));
  await assert.rejects(analyze(logFile()), (e) => e.status === 502 && e.code === null && /Bad Gateway/.test(e.message));
  stubFetch(async () => new Response('<html>proxy error</html>', { status: 502 }));
  await assert.rejects(analyze(logFile()), (e) => e.status === 502 && !/</.test(e.message));
});

test('describeError: 413 shows the backend message and its limit; 404 means expired', async () => {
  const { describeError: d } = await import('../../js/ui.js');
  stubFetch(async () => envelope(413, 'file_too_large', 'The file is larger than the 5242880 byte limit.', { max_bytes: 5242880 }));
  const e413 = await analyze(logFile()).catch((e) => e);
  const t413 = d(e413);
  assert.equal(t413.title, 'File too large');
  assert.equal(t413.text, 'The file is larger than the 5242880 byte limit.');
  assert.match(t413.detail, /up to 5\.0 MB/);

  stubFetch(async () => envelope(404, 'not_found', 'No analysis with this ID exists. It may have expired.'));
  const e404 = await getResults(ID).catch((e) => e);
  const t404 = d(e404);
  assert.equal(t404.text, EXPIRED_MESSAGE);
  assert.equal(t404.title, 'This analysis has expired');
  assert.equal(d(new Error('boom')).title, 'Something went wrong');
});

test('analyze: times out via AbortController', async () => {
  mock.timers.enable({ apis: ['setTimeout'] });
  try {
    stubFetch((url, init) => new Promise((_, reject) => {
      init.signal.addEventListener('abort', () => reject(Object.assign(new Error('aborted'), { name: 'AbortError' })));
    }));
    const caught = assert.rejects(analyze(logFile()), (e) => e.kind === 'timeout');
    mock.timers.tick(331_000); // analyze timeout is 330 s (above the backend's 300 s upload limit)
    await caught;
  } finally {
    mock.timers.reset();
  }
});

test('getResults: validates the id, the required fields, and maps 404 to "expired"', async () => {
  let url;
  stubFetch(async (u) => { url = u; return json(200, result()); });
  const { origin, raw } = await getResults(ID);
  assert.equal(origin, 'live');
  assert.equal(raw.analysis_id, ID);
  assert.equal(url, `http://127.0.0.1:9000/api/results/${ID}`);

  let called = false;
  stubFetch(async () => { called = true; return json(200, result()); });
  await assert.rejects(getResults('../etc/passwd'), (e) => e.status === 404 && e.message === EXPIRED_MESSAGE);
  assert.equal(called, false, 'a malformed id never reaches the network');

  stubFetch(async () => json(200, { hello: 'world' }));
  await assert.rejects(getResults(ID), (e) => e.kind === 'invalid_response' && /total_entries/.test(e.message));
  stubFetch(async () => envelope(404, 'not_found', 'No analysis with this ID exists. It may have expired.'));
  await assert.rejects(getResults(ID), (e) => e.status === 404 && e.code === 'not_found' && e.message === EXPIRED_MESSAGE);
});

test('getReport: uses report.url, takes the filename from Content-Disposition, falls back to report.filename', async () => {
  let url;
  const md = '# Bluetooth Log Analysis Report\n';
  stubFetch(async (u) => { url = u; return new Response(md, { status: 200, headers: { 'content-type': 'text/markdown', 'content-disposition': 'attachment; filename="bluetooth-report-01234567.md"' } }); });
  const rep = await getReport(ID, { reportUrl: `/api/results/${ID}/report`, fallbackFilename: 'fallback.md' });
  assert.equal(rep.text, md);
  assert.equal(rep.origin, 'live');
  assert.equal(rep.filename, 'bluetooth-report-01234567.md');
  assert.equal(url, `http://127.0.0.1:9000/api/results/${ID}/report`);

  stubFetch(async () => new Response(md, { status: 200 })); // header not exposed
  assert.equal((await getReport(ID, { reportUrl: `/api/results/${ID}/report`, fallbackFilename: 'bluetooth-report-01234567.md' })).filename, 'bluetooth-report-01234567.md');

  // a report.url that does not point at our results API is ignored
  stubFetch(async (u) => { url = u; return new Response(md, { status: 200 }); });
  await getReport(ID, { reportUrl: 'http://evil.test/x', fallbackFilename: null });
  assert.equal(url, `http://127.0.0.1:9000/api/results/${ID}/report`);

  stubFetch(async () => new Response('  \n', { status: 200 }));
  await assert.rejects(getReport(ID), (e) => e.kind === 'invalid_response');
  stubFetch(async () => envelope(404, 'not_found', 'x'));
  await assert.rejects(getReport(ID), (e) => e.code === 'not_found' && e.message === EXPIRED_MESSAGE);
});

test('filenameFromDisposition accepts plain names only', () => {
  assert.equal(filenameFromDisposition('attachment; filename="bluetooth-report-abcdef12.md"'), 'bluetooth-report-abcdef12.md');
  assert.equal(filenameFromDisposition('attachment; filename=report.md'), 'report.md');
  assert.equal(filenameFromDisposition('attachment; filename="../../etc/passwd"'), null);
  assert.equal(filenameFromDisposition(null), null);
});

test('validateResults and pickMockName', () => {
  assert.deepEqual(validateResults(result()), []);
  assert.equal(validateResults([]).length, 1);
  assert.equal(validateResults({}).length, 4);
  assert.equal(validateResults({ total_entries: 1, severity_counts: {}, findings: [] }).length, 1, 'entries is required');
  assert.equal(pickMockName('journal_json_sample.log'), 'mock-journal-json');
  assert.equal(pickMockName('DMESG-dump.log'), 'mock-dmesg');
  assert.equal(pickMockName('my_large_log.txt'), 'mock-large');
  assert.equal(pickMockName('whatever.txt'), 'mock-journal');
});

test('validateFile: size limit comes from the caller, extension is only a hint', () => {
  const MiB = 1024 * 1024;
  const limits = { maxBytes: 5 * MiB };
  assert.deepEqual(validateFile({ name: 'a.log', size: 10 }, limits), { ok: true });
  assert.deepEqual(validateFile({ name: 'A.LOG', size: 10 }, limits), { ok: true });
  assert.equal(validateFile({ name: 'a.log', size: 5 * MiB }, limits).ok, true, 'exactly the limit is allowed');
  const over = validateFile({ name: 'a.log', size: 5 * MiB + 1 }, limits);
  assert.equal(over.ok, false);
  assert.match(over.error, /accepts files up to 5\.0 MB/);
  assert.equal(validateFile({ name: 'a.log', size: 6 * MiB }, { maxBytes: 8 * MiB }).ok, true, 'a larger backend limit is honoured');
  assert.equal(validateFile({ name: 'a.log', size: 2 * MiB }, { maxBytes: 1 * MiB }).ok, false, 'a smaller backend limit is honoured');
  assert.match(validateFile({ name: 'a.log', size: 0 }, limits).error, /empty/);
  assert.equal(validateFile(null, limits).ok, false);
  // unusual or missing extension: allowed, with a hint (the backend checks content)
  const odd = validateFile({ name: 'bluetooth.log.1', size: 10 }, limits);
  assert.equal(odd.ok, true);
  assert.match(odd.hint, /“\.1” is not a usual log extension/);
  assert.match(validateFile({ name: 'noext', size: 10 }, limits).hint, /no extension/);
});
