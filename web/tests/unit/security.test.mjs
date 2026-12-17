// Phase 3 regression tests: API origin policy, file-name safety, storage, error text.
// Stubbed fetch and storage; no real backend, no DOM.
import test from 'node:test';
import assert from 'node:assert/strict';

const store = () => {
  const m = new Map();
  return { getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)), removeItem: (k) => m.delete(k), _m: m };
};
globalThis.localStorage = store();
globalThis.sessionStorage = store();
const PAGE = 'http://127.0.0.1:8000';
const at = (search) => { globalThis.location = { search, origin: PAGE, href: `${PAGE}/${search}` }; };
at('');

const { parseApiBase, getConfig, setConfig, approvedRemoteOrigin } = await import('../../js/config.js');
const { displayName, messageText, isSafeDownloadName, safeDownloadName } = await import('../../js/safe.js');
const api = await import('../../js/api.js');
const { describeError } = await import('../../js/ui.js').catch(() => ({}));
const { normalizeResult, historyRow } = await import('../../js/model.js');

const ID = '0123456789abcdef0123456789abcdef';
const json = (status, body, headers = {}) => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json', ...headers } });

test('parseApiBase: empty, same origin and loopback are accepted', () => {
  assert.deepEqual(parseApiBase('', PAGE), { ok: true, base: '', origin: PAGE, kind: 'same-origin' });
  assert.equal(parseApiBase(PAGE, PAGE).kind, 'same-origin');
  for (const ok of ['http://localhost:8000', 'http://127.0.0.1:9000/', 'http://127.1.2.3:1', 'http://dev.localhost:8000']) {
    const r = parseApiBase(ok, PAGE);
    assert.equal(r.ok, true, ok);
    assert.equal(r.kind, 'local', ok);
  }
  assert.equal(parseApiBase('http://127.0.0.1:9000/', PAGE).base, 'http://127.0.0.1:9000');
});

test('parseApiBase: plain http to another host is refused', () => {
  for (const bad of ['http://evil.example', 'http://192.168.1.20:8000', 'http://10.0.0.5', 'http://127.0.0.1.evil.example', 'http://localhost.evil.example']) {
    const r = parseApiBase(bad, PAGE);
    assert.equal(r.ok, false, bad);
    assert.equal(r.code, 'insecure_remote', bad);
  }
});

test('parseApiBase: malformed, odd schemes, credentials, query and fragment are refused', () => {
  assert.equal(parseApiBase('not a url', PAGE).code, 'invalid_url');
  for (const s of ['javascript:alert(1)', 'file:///etc/passwd', 'ftp://x.example', 'data:text/html,hi']) assert.equal(parseApiBase(s, PAGE).code, 'invalid_scheme', s);
  assert.equal(parseApiBase('https://user:pw@api.example', PAGE).code, 'credentials_in_url');
  assert.equal(parseApiBase('https://api.example/?x=1', PAGE).code, 'invalid_url');
  assert.equal(parseApiBase('https://api.example/#frag', PAGE).code, 'invalid_url');
});

test('parseApiBase: an https host that is not this computer is "remote" (needs approval)', () => {
  const r = parseApiBase('https://api.example.org/base/', PAGE);
  assert.deepEqual(r, { ok: true, base: 'https://api.example.org/base', origin: 'https://api.example.org', kind: 'remote' });
});

test('getConfig: a link cannot point uploads at a remote server', () => {
  globalThis.localStorage = store();
  at('?mode=live&api=https://evil.example');
  const c = getConfig();
  assert.equal(c.apiIssue.code, 'remote_not_approved');
  assert.equal(c.apiBase, '');
  assert.match(c.apiIssue.message, /evil\.example/);
  at('?mode=live&api=http://evil.example');
  assert.equal(getConfig().apiIssue.code, 'insecure_remote');
  at('?mode=live&api=http://127.0.0.1:8010');
  assert.equal(getConfig().apiIssue, null);
  assert.equal(getConfig().apiBase, 'http://127.0.0.1:8010');
});

test('getConfig: a stored remote address works only for the origin the user approved', () => {
  globalThis.localStorage = store();
  at('?mode=live');
  assert.equal(setConfig({ mode: 'live', apiBase: 'https://api.example.org' }).ok, false, 'no approval, nothing saved');
  assert.equal(globalThis.localStorage.getItem('bla.apiBase'), null);
  assert.equal(setConfig({ mode: 'live', apiBase: 'https://api.example.org', approveRemote: true }).ok, true);
  assert.equal(getConfig().apiIssue, null);
  assert.equal(getConfig().apiKind, 'remote');
  assert.equal(approvedRemoteOrigin(), 'https://api.example.org');
  // A link naming a different remote origin is still blocked.
  at('?mode=live&api=https://other.example');
  assert.equal(getConfig().apiIssue.code, 'remote_not_approved');
  // Switching back to a local address drops the approval.
  at('?mode=live');
  assert.equal(setConfig({ apiBase: 'http://localhost:8000' }).ok, true);
  assert.equal(approvedRemoteOrigin(), null);
  // A tampered stored value is checked again on every read.
  globalThis.localStorage.setItem('bla.apiBase', 'http://evil.example');
  assert.equal(getConfig().apiIssue.code, 'insecure_remote');
  assert.equal(setConfig({ apiBase: 'http://evil.example' }).ok, false);
});

test('requests are refused, not redirected, when the API address is blocked (fetch is never called)', async () => {
  globalThis.localStorage = store();
  let calls = 0;
  globalThis.fetch = async () => { calls += 1; return json(200, { status: 'ok' }); };
  at('?mode=live&api=https://evil.example');
  await assert.rejects(api.health(), (e) => e.kind === 'bad_request' && e.code === 'api_address_blocked');
  await assert.rejects(api.analyze(new File(['x'], 'a.log')), (e) => e.code === 'api_address_blocked');
  await assert.rejects(api.deleteResult(ID), (e) => e.code === 'api_address_blocked');
  assert.equal(calls, 0);
});

test('live requests are sent without cache, referrer or redirects', async () => {
  globalThis.localStorage = store();
  at('?mode=live&api=http://127.0.0.1:9000');
  let seen;
  globalThis.fetch = async (url, init) => { seen = { url, init }; return json(200, { status: 'ok' }); };
  await api.health();
  assert.equal(seen.url, 'http://127.0.0.1:9000/api/health');
  assert.equal(seen.init.cache, 'no-store');
  assert.equal(seen.init.redirect, 'error');
  assert.equal(seen.init.referrerPolicy, 'no-referrer');
});

test('displayName removes direction overrides, controls and zero-width characters and bounds the length', () => {
  assert.equal(displayName('report\u202Egpj.exe'), 'report gpj.exe');
  assert.equal(displayName('a\u0000b\u0007c\u200Bd\u2066e\u2069'), 'a b c d e');
  assert.equal(displayName('  many   spaces\n\tand lines '), 'many spaces and lines');
  assert.equal(displayName(''), '(unnamed file)');
  assert.equal(displayName(null), '(unnamed file)');
  assert.equal(displayName('\u202E\u202D'), '(unnamed file)');
  const long = `${'x'.repeat(500)}.log`;
  const shown = displayName(long);
  assert.ok(shown.length <= 120, String(shown.length));
  assert.ok(shown.endsWith('xxx.log'), shown);
  assert.equal(displayName('<img src=x onerror=alert(1)>.log'), '<img src=x onerror=alert(1)>.log', 'markup stays text, it is not altered');
});

test('messageText bounds and cleans backend messages', () => {
  assert.equal(messageText('bad\u202E thing'), 'bad thing');
  assert.ok(messageText('y'.repeat(1000)).length <= 300);
});

test('isSafeDownloadName: only plain names', () => {
  for (const ok of ['bluetooth-report-01234567.md', 'a.log', 'x_y-z.1.json', 'A']) assert.equal(isSafeDownloadName(ok), true, ok);
  const bad = ['', '.', '..', '.bashrc', '../x.md', 'a/b.md', 'a\\b.md', '..\\x', 'a..b.md', 'name with space.md', 'caf\u00e9.md', 'a\u202Egpj.md', 'x\n.md', '-rf', 'y'.repeat(101), 'report.md\u0000.exe', null, undefined, 5, 'C:\\x'];
  for (const b of bad) assert.equal(isSafeDownloadName(b), false, JSON.stringify(b));
  assert.equal(safeDownloadName('../x'), null);
  assert.equal(safeDownloadName('ok.md'), 'ok.md');
});

test('filenameFromDisposition rejects traversal, hidden, directional and over-long names', () => {
  const f = api.filenameFromDisposition;
  assert.equal(f('attachment; filename="bluetooth-report-abcdef12.md"'), 'bluetooth-report-abcdef12.md');
  for (const h of ['attachment; filename="../../etc/passwd"', 'attachment; filename=".bashrc"', 'attachment; filename=".."', 'attachment; filename="a\u202Egpj.md"', `attachment; filename="${'a'.repeat(200)}.md"`, 'attachment; filename="a/b.md"', 'attachment; filename="x..md"', 'inline', '']) {
    assert.equal(f(h), null, h);
  }
});

test('getReport: a malicious report.filename falls back to null, never to the unsafe name', async () => {
  globalThis.localStorage = store();
  at('?mode=live&api=http://127.0.0.1:9000');
  globalThis.fetch = async () => new Response('# Report\nok', { status: 200, headers: { 'content-disposition': 'attachment; filename="../../evil.sh"' } });
  const r = await api.getReport(ID, { reportUrl: `/api/results/${ID}/report`, fallbackFilename: '..\\..\\evil.bat' });
  assert.equal(r.filename, null);
  const ok = await api.getReport(ID, { reportUrl: `/api/results/${ID}/report`, fallbackFilename: 'bluetooth-report-01234567.md' });
  assert.equal(ok.filename, 'bluetooth-report-01234567.md');
});

test('getReport only follows a report.url that is our own results API', async () => {
  globalThis.localStorage = store();
  at('?mode=live&api=http://127.0.0.1:9000');
  const urls = [];
  globalThis.fetch = async (u) => { urls.push(u); return new Response('# r', { status: 200 }); };
  for (const evil of ['https://evil.example/steal', '//evil.example/x', 'javascript:alert(1)', `/api/results/${ID}/report?x=1`, '/api/results/../../x']) {
    await api.getReport(ID, { reportUrl: evil });
  }
  assert.deepEqual([...new Set(urls)], [`http://127.0.0.1:9000/api/results/${ID}/report`]);
});

test('error text: a non-JSON error body is never echoed, and a backend message is bounded', async () => {
  globalThis.localStorage = store();
  at('?mode=live&api=http://127.0.0.1:9000');
  globalThis.fetch = async () => new Response('Traceback ... 00:11:22:33:44:55 secret log line', { status: 502, statusText: 'Bad Gateway' });
  await assert.rejects(api.health(), (e) => e.kind === 'http' && !/secret|00:11/.test(e.message) && /HTTP 502/.test(e.message));
  globalThis.fetch = async () => json(400, { error: { code: 'invalid_request', message: `bad\u202E ${'z'.repeat(2000)}`, details: {} } });
  await assert.rejects(api.health(), (e) => e.message.length <= 300 && !e.message.includes('\u202E'));
});

test('describeError for a network error shows the server address only, not result paths or ids', async () => {
  globalThis.localStorage = store();
  at('?mode=live&api=http://127.0.0.1:9000');
  globalThis.fetch = async () => { throw new TypeError('Failed to fetch'); };
  let error;
  try { await api.getResults(ID); } catch (e) { error = e; }
  assert.equal(error.kind, 'network');
  const { detail } = describeError({ ...error, name: 'ApiError', kind: 'network', detail: undefined, url: error.url, message: error.message });
  assert.equal(detail, 'http://127.0.0.1:9000');
  assert.ok(!String(detail).includes(ID));
});

test('model: the source (file name) is cleaned for display', () => {
  const raw = { analysis_id: ID, source: 'log\u202Egpj.txt', total_entries: 0, severity_counts: { ERROR: 0, WARNING: 0, INFO: 0 }, findings: [], entries: [] };
  assert.equal(normalizeResult(raw, 'live').source, 'log gpj.txt');
  const row = historyRow({ analysis_id: ID, source: '\u202E\u0000', generated_at: '2026-01-01T00:00:00Z', expires_at: null, redacted: false, total_entries: 1, severity_counts: { ERROR: 0, WARNING: 0, INFO: 1 }, finding_count: 0, report: { available: false } });
  assert.equal(row.source, '(unnamed file)');
});

test('state: the last analysis id lives in sessionStorage only, and an old localStorage copy is removed', async () => {
  globalThis.localStorage = store();
  globalThis.sessionStorage = store();
  globalThis.localStorage.setItem('bla.lastAnalysis', JSON.stringify({ id: ID, mode: 'live' }));
  at('?mode=live&api=http://127.0.0.1:9000');
  globalThis.fetch = async () => json(200, { analysis_id: ID, source: 'a.log', redacted: true, total_entries: 0, severity_counts: { ERROR: 0, WARNING: 0, INFO: 0 }, findings: [], entries: [] });
  const state = await import('../../js/state.js');
  await state.loadAnalysis(ID);
  assert.equal(globalThis.localStorage.getItem('bla.lastAnalysis'), null, 'old copy removed');
  assert.deepEqual(JSON.parse(globalThis.sessionStorage.getItem('bla.lastAnalysis')), { id: ID, mode: 'live' });
  assert.equal(state.lastAnalysisId(), ID);
  state.forgetLast();
  assert.equal(globalThis.sessionStorage.getItem('bla.lastAnalysis'), null);
  assert.equal([...globalThis.localStorage._m.keys()].some((k) => k.includes('last') || k.includes(ID)), false);
});

test('describeError: 403 forbidden is explained by details.reason, without echoing the response', () => {
  const mk = (details) => new api.ApiError('http', 'This request was refused because its Host ...', { status: 403, code: 'forbidden', details });
  const host = describeError(mk({ reason: 'host' }));
  assert.equal(host.title, 'Request refused by the backend');
  assert.match(host.detail, /BTLA_ALLOWED_HOSTS/);
  const origin = describeError(mk({ reason: 'origin' }));
  assert.match(origin.detail, /BTLA_CORS_ORIGINS/);
  assert.equal(describeError(mk({ reason: '<script>x</script>' })).detail, 'The backend refused this request.');
  assert.equal(describeError(mk(undefined)).detail, 'The backend refused this request.');
});

test('describeError: 413 shows the byte limit or the line limit', () => {
  const bytes = describeError(new api.ApiError('http', 'too big', { status: 413, code: 'file_too_large', details: { max_bytes: 5242880, received_bytes: 6000000 } }));
  assert.match(bytes.detail, /5(\.0)? MB|5 MiB|5,?242,?880|5\.0 MiB/i);
  const lines = describeError(new api.ApiError('http', 'The file has more than 200000 lines.', { status: 413, code: 'file_too_large', details: { max_lines: 200000 } }));
  assert.equal(lines.detail, 'The backend accepts logs of up to 200,000 lines.');
  assert.equal(lines.title, 'File too large');
});

test('getConfig: a page served over plain http from another computer is flagged, localhost and https are not', () => {
  globalThis.localStorage = store();
  const set = (origin) => { const u = new URL(origin); globalThis.location = { search: '?mode=live', origin, href: origin, protocol: u.protocol, hostname: u.hostname, host: u.host }; };
  set('http://192.168.1.20:8000');
  assert.equal(getConfig().pageUnencrypted, true);
  assert.equal(getConfig().apiIssue, null, 'still usable: the backend was started with --allow-remote on purpose');
  set('http://fedora.local:8000');
  assert.equal(getConfig().pageUnencrypted, true);
  for (const ok of ['http://127.0.0.1:8000', 'http://localhost:8000', 'https://tools.example.org']) {
    set(ok);
    assert.equal(getConfig().pageUnencrypted, false, ok);
  }
  at('');
});

test('retryAfterSeconds: whole seconds only, bounded; a date or a missing header gives null', () => {
  const r = (v) => api.retryAfterSeconds({ headers: new Headers(v === undefined ? {} : { 'retry-after': v }) });
  assert.equal(r('2'), 2);
  assert.equal(r(' 7 '), 7);
  assert.equal(r('0'), 1);
  assert.equal(r('9999'), 60);
  assert.equal(r('Wed, 21 Oct 2026 07:28:00 GMT'), null);
  assert.equal(r('-3'), null);
  assert.equal(r('2; evil'), null);
  assert.equal(r(undefined), null);
});

test('503 busy: the error carries code, details and Retry-After; describeError explains it and says the file is kept', async () => {
  globalThis.localStorage = store();
  at('?mode=live&api=http://127.0.0.1:9000');
  const body = { error: { code: 'busy', message: 'The server is busy with other uploads. Try again in a moment.', details: { max_concurrent_uploads: 4 } } };
  globalThis.fetch = async () => new Response(JSON.stringify(body), { status: 503, headers: { 'content-type': 'application/json', 'retry-after': '3' } });
  let error;
  try { await api.analyze(new File(['x'], 'a.log')); } catch (e) { error = e; }
  assert.equal(error.status, 503);
  assert.equal(error.code, 'busy');
  assert.equal(error.retryAfter, 3);
  assert.equal(error.details.max_concurrent_uploads, 4);
  const d = describeError(error);
  assert.equal(d.title, 'The backend is busy');
  assert.match(d.detail, /4 at a time/);
  assert.match(d.detail, /still selected/);
  assert.match(d.detail, /in about 3 seconds/);
  // header hidden by CORS: the backend's usual 2 seconds
  globalThis.fetch = async () => new Response(JSON.stringify(body), { status: 503, headers: { 'content-type': 'application/json' } });
  try { await api.analyze(new File(['x'], 'a.log')); } catch (e) { error = e; }
  assert.equal(error.retryAfter, null);
  assert.match(describeError(error).detail, /in about 2 seconds/);
});

test('describeError: 408 request_timeout explains idle and total, keeps the file, and never says "unreachable"', () => {
  const mk = (details) => new api.ApiError('http', 'The upload was too slow.', { status: 408, code: 'request_timeout', details });
  const idle = describeError(mk({ reason: 'idle', timeout_seconds: 30 }));
  assert.equal(idle.title, 'The upload timed out');
  assert.match(idle.detail, /No data reached the backend for 30 seconds/);
  assert.match(idle.detail, /still selected/);
  assert.match(idle.detail, /not analysed or stored/);
  const total = describeError(mk({ reason: 'total', timeout_seconds: 300 }));
  assert.match(total.detail, /took longer than 300 seconds/);
  assert.match(total.detail, /still selected/);
  for (const bad of [undefined, {}, { reason: '<b>x</b>' }, { reason: 'idle', timeout_seconds: '30; evil' }, { reason: 'total', timeout_seconds: -5 }, { reason: 'idle', timeout_seconds: NaN }]) {
    const d = describeError(mk(bad));
    assert.ok(!/unreachable|<b>|evil/i.test(`${d.title} ${d.detail}`), JSON.stringify(bad));
    assert.match(d.detail, /still selected/);
  }
  assert.match(describeError(mk({ reason: 'idle', timeout_seconds: '30; evil' })).detail, /for a while/, 'a non-number is not shown');
  assert.match(describeError(mk({ reason: 'bogus' })).detail, /too slow and the backend cancelled/);
});

test('408 from the backend is an ApiError with its code and details, not a network error', async () => {
  globalThis.localStorage = store();
  at('?mode=live&api=http://127.0.0.1:9000');
  globalThis.fetch = async () => json(408, { error: { code: 'request_timeout', message: 'Upload too slow.', details: { reason: 'idle', timeout_seconds: 30 } } });
  let error;
  try { await api.analyze(new File(['x'], 'a.log')); } catch (e) { error = e; }
  assert.equal(error.kind, 'http');
  assert.equal(error.status, 408);
  assert.equal(error.code, 'request_timeout');
  assert.deepEqual(error.details, { reason: 'idle', timeout_seconds: 30 });
});

test('503 busy with an invalid Retry-After falls back to 2 seconds; a valid one is shown', async () => {
  globalThis.localStorage = store();
  at('?mode=live&api=http://127.0.0.1:9000');
  const body = { error: { code: 'busy', message: 'Busy.', details: { max_concurrent_uploads: 4 } } };
  for (const [header, expected] of [['soon', 2], ['', 2], ['-1', 2], ['Wed, 21 Oct 2026 07:28:00 GMT', 2], ['7', 7], ['0', 1], ['500', 60]]) {
    globalThis.fetch = async () => new Response(JSON.stringify(body), { status: 503, headers: { 'content-type': 'application/json', ...(header === '' ? {} : { 'retry-after': header }) } });
    let error;
    try { await api.analyze(new File(['x'], 'a.log')); } catch (e) { error = e; }
    const wait = describeError(error).detail.match(/in about (\d+) second/);
    assert.ok(wait, header);
    assert.equal(Number(wait[1]), expected, `Retry-After ${JSON.stringify(header)}`);
  }
});

test('timeout alignment: the analyze timeout is above the backend total upload limit (300 s)', async () => {
  const { TIMEOUTS_MS } = await import('../../js/config.js');
  const BACKEND_TOTAL_UPLOAD_TIMEOUT_MS = 300 * 1000; // BTLA_UPLOAD_TOTAL_TIMEOUT_SECONDS default, contract section 5
  assert.equal(TIMEOUTS_MS.analyze, 330000);
  assert.ok(TIMEOUTS_MS.analyze > BACKEND_TOTAL_UPLOAD_TIMEOUT_MS, 'the backend 408 must be able to arrive first');
});

test('a real 408 arriving after 305 s is an HTTP request_timeout error, not the page\'s own timeout; silence past 330 s is', async (t) => {
  globalThis.localStorage = store();
  at('?mode=live&api=http://127.0.0.1:9000');
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const envelope = { error: { code: 'request_timeout', message: 'Upload too slow.', details: { reason: 'total', timeout_seconds: 300 } } };
  // the backend answers 408 after 305 s of a slow upload
  globalThis.fetch = (url, init) => new Promise((resolve, reject) => {
    init.signal.addEventListener('abort', () => reject(Object.assign(new Error('aborted'), { name: 'AbortError' })));
    setTimeout(() => resolve(json(408, envelope)), 305000);
  });
  const pending = api.analyze(new File(['x'], 'slow.log')).then(() => null, (e) => e);
  t.mock.timers.tick(305000);
  const error = await pending;
  assert.equal(error.kind, 'http', `got ${error.kind}: ${error.message}`);
  assert.equal(error.status, 408);
  assert.equal(error.code, 'request_timeout');
  assert.equal(error.details.reason, 'total');
  // no answer at all: the page gives up only after 330 s, with its own timeout error
  globalThis.fetch = (url, init) => new Promise((resolve, reject) => {
    init.signal.addEventListener('abort', () => reject(Object.assign(new Error('aborted'), { name: 'AbortError' })));
  });
  const silent = api.analyze(new File(['x'], 'slow.log')).then(() => null, (e) => e);
  t.mock.timers.tick(329000);
  await Promise.resolve();
  let early = true;
  silent.then(() => { early = false; });
  await Promise.resolve();
  assert.equal(early, true, 'still waiting at 329 s');
  t.mock.timers.tick(2000);
  const gaveUp = await silent;
  assert.equal(gaveUp.kind, 'timeout');
  assert.match(gaveUp.message, /330 seconds/);
});
