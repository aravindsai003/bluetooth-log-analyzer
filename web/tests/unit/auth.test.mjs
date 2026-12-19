// Accounts: session storage rules, where the token is sent, 401 handling, and response validation.
// Stubbed fetch and storage; no real backend (the real one is covered by the LIVE-AUTH browser group).
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const store = () => {
  const m = new Map();
  return { getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)), removeItem: (k) => m.delete(k), _m: m };
};
globalThis.localStorage = store();
globalThis.sessionStorage = store();
const PAGE = 'http://127.0.0.1:8000';
globalThis.location = { search: '?mode=live&api=http://127.0.0.1:9000', origin: PAGE, href: `${PAGE}/` };

const session = await import('../../js/session.js');
const api = await import('../../js/api.js');
const { describeError } = await import('../../js/ui.js').catch(() => ({}));

const TOKEN = 'q7Zk2mXv9RcLw3TnB8yHfJd5GaPs1UeOxN4iVhYt6Kc';
const API = 'http://127.0.0.1:9000';
const USER = { userId: '11111111222233334444555555555555', email: 'alice@example.com', role: 'user' };
const json = (status, body, headers = {}) => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json', ...headers } });
const envelope = (status, code, message, details = {}) => json(status, { error: { code, message, details } });
const signIn = (over = {}) => session.startSession({ token: TOKEN, expiresAt: Date.now() + 3600_000, user: USER, ...over }, API);
const reset = () => { session._resetSessionForTests(); sessionStorage._m.clear(); localStorage._m.clear(); };

test('session: kept in sessionStorage only, restored after a reload, never in localStorage', () => {
  reset();
  assert.equal(session.currentUser(), null);
  signIn();
  assert.deepEqual(session.currentUser(), USER);
  assert.ok(sessionStorage.getItem('bla.session').includes(TOKEN));
  assert.equal(localStorage._m.size, 0);
  // a "reload": module state is gone, storage remains
  const stored = sessionStorage.getItem('bla.session');
  session._resetSessionForTests();
  sessionStorage.setItem('bla.session', stored);
  assert.deepEqual(session.currentUser(), USER);
});

test('session: an expired, malformed or tampered stored session counts as signed out and is removed', () => {
  for (const bad of [
    { token: TOKEN, apiOrigin: API, expiresAt: Date.now() - 1000, user: USER },
    { token: 'short', apiOrigin: API, expiresAt: Date.now() + 1e6, user: USER },
    { token: TOKEN, apiOrigin: API, expiresAt: Date.now() + 1e6, user: { ...USER, role: 'root' } },
    { token: TOKEN, apiOrigin: API, expiresAt: 'tomorrow', user: USER },
  ]) {
    reset();
    sessionStorage.setItem('bla.session', JSON.stringify(bad));
    assert.equal(session.currentUser(), null);
    assert.equal(sessionStorage.getItem('bla.session'), null);
  }
  reset();
  sessionStorage.setItem('bla.session', '{not json');
  assert.equal(session.currentUser(), null);
});

test('session: the token is handed out only for the origin that issued it', () => {
  reset();
  signIn();
  assert.equal(session.tokenFor(API), TOKEN);
  assert.equal(session.tokenFor('http://127.0.0.1:9001'), null);
  assert.equal(session.tokenFor('https://evil.example'), null);
});

test('session: ending it clears storage and tells listeners why', () => {
  reset();
  const seen = [];
  session.onSessionChange((s, reason) => seen.push([s, reason]));
  signIn();
  session.endSession('expired');
  session.endSession('expired'); // already signed out: no second event
  assert.deepEqual(seen.map(([, r]) => r), ['signed-in', 'expired']);
  assert.equal(sessionStorage.getItem('bla.session'), null);
  assert.equal(session.currentUser(), null);
});

test('request: sends the bearer token to its own API only, and not to public endpoints', async () => {
  reset();
  signIn();
  const seen = [];
  globalThis.fetch = async (url, init) => { seen.push([url, init?.headers?.Authorization]); return json(200, { status: 'ok' }); };
  await api.health().catch(() => {});
  await api.getAuthConfig().catch(() => {});
  assert.ok(seen.some(([u, a]) => u.endsWith('/api/health') && a === `Bearer ${TOKEN}`), 'health is not a public-endpoint exception in request(), only the auth ones are');
  const cfg = seen.find(([u]) => u.endsWith('/api/auth/config'));
  assert.equal(cfg[1], undefined, 'auth config is sent without a token');
  seen.length = 0;
  globalThis.fetch = async (url, init) => { seen.push([url, init?.headers?.Authorization]); return json(200, { token: TOKEN, token_type: 'Bearer', expires_at: '2099-01-01T00:00:00Z', user: { user_id: USER.userId, email: USER.email, role: 'user' } }); };
  await api.login('a@example.com', 'a-long-enough-password');
  assert.equal(seen[0][1], undefined, 'login is sent without a token');
});

test('request: the token is not sent after the API address changed to another origin', async () => {
  reset();
  session.startSession({ token: TOKEN, expiresAt: Date.now() + 1e6, user: USER }, 'http://127.0.0.1:9999');
  const seen = [];
  globalThis.fetch = async (url, init) => { seen.push(init?.headers?.Authorization); return json(200, { items: [], total: 0, limit: 50, offset: 0 }); };
  await api.listResults().catch(() => {});
  assert.deepEqual(seen, [undefined]);
});

test('request: a 401 unauthorized ends the session; invalid_credentials and a wrong current password do not', async () => {
  reset();
  signIn();
  const reasons = [];
  session.onSessionChange((s, r) => reasons.push(r));
  globalThis.fetch = async () => envelope(400, 'invalid_request', 'The current password is wrong.', { field: 'current_password' });
  await assert.rejects(api.changePassword('x', 'y'), (e) => e.code === 'invalid_request' && e.details.field === 'current_password');
  assert.deepEqual(reasons, []);
  assert.ok(session.currentUser());
  globalThis.fetch = async () => envelope(401, 'unauthorized', 'Sign in to use this endpoint.');
  await assert.rejects(api.listResults(), (e) => e.status === 401 && e.code === 'unauthorized');
  assert.deepEqual(reasons, ['expired']);
  assert.equal(session.currentUser(), null);
  // a failed sign-in is not a session event
  signIn();
  reasons.length = 0;
  globalThis.fetch = async () => envelope(401, 'invalid_credentials', 'The email or password is wrong.');
  await assert.rejects(api.login('a@example.com', 'wrong'), (e) => e.code === 'invalid_credentials');
  assert.deepEqual(reasons, []);
});

test('login: sends JSON, validates the answer, never puts the password in an error', async () => {
  reset();
  let body;
  globalThis.fetch = async (url, init) => {
    body = { url, type: init.headers['Content-Type'], data: JSON.parse(init.body), method: init.method };
    return json(200, { token: TOKEN, token_type: 'Bearer', expires_at: '2026-12-11T13:30:07Z', user: { user_id: USER.userId, email: USER.email, role: 'user' } });
  };
  const out = await api.login('alice@example.com', 'Hunter2-Hunter2');
  assert.deepEqual(body, { url: `${API}/api/auth/login`, type: 'application/json', data: { email: 'alice@example.com', password: 'Hunter2-Hunter2' }, method: 'POST' });
  assert.equal(out.token, TOKEN);
  assert.equal(out.expiresAt, Date.parse('2026-12-11T13:30:07Z'));
  assert.deepEqual(out.user, USER);
  for (const broken of [{}, { token: TOKEN }, { token: TOKEN, token_type: 'Basic', expires_at: '2026-12-11T13:30:07Z', user: {} }, { token: TOKEN, token_type: 'Bearer', expires_at: 'soon', user: { user_id: 'a', email: 'b', role: 'user' } }, { token: TOKEN, token_type: 'Bearer', expires_at: '2026-12-11T13:30:07Z', user: { user_id: 'a', email: 'b', role: 'owner' } }]) {
    globalThis.fetch = async () => json(200, broken);
    await assert.rejects(api.login('a@example.com', 'SecretSecret-1'), (e) => e.kind === 'invalid_response' && !JSON.stringify(e.message).includes('SecretSecret-1'));
  }
});

test('getAuthConfig: parses the contract example; a backend without accounts (404) means off', async () => {
  reset();
  globalThis.fetch = async () => json(200, { auth_mode: 'required', registration: 'closed', password_min_length: 10, password_max_length: 128, password_reset_available: false });
  assert.deepEqual(await api.getAuthConfig(), { mode: 'required', registration: 'closed', passwordMin: 10, passwordMax: 128, resetAvailable: false });
  globalThis.fetch = async () => envelope(404, 'not_found', 'Not found.');
  assert.equal((await api.getAuthConfig()).mode, 'off');
  globalThis.fetch = async () => json(200, { auth_mode: 'maybe' });
  await assert.rejects(api.getAuthConfig(), (e) => e.kind === 'invalid_response');
  globalThis.fetch = async () => envelope(500, 'internal_error', 'An unexpected error occurred.');
  await assert.rejects(api.getAuthConfig(), (e) => e.status === 500);
});

test('admin: list and metrics are validated; PATCH sends only the fields given', async () => {
  reset();
  signIn();
  const row = { user_id: USER.userId, email: USER.email, role: 'user', is_active: true, created_at: '2026-12-11T05:30:05Z', last_login_at: null, analyses_stored: 2, locked: false };
  globalThis.fetch = async () => json(200, { items: [row], total: 1, limit: 50, offset: 0 });
  const list = await api.adminListUsers();
  assert.equal(list.items[0].isActive, true);
  assert.equal(list.items[0].lastLoginAt, null);
  globalThis.fetch = async () => json(200, { items: [{ ...row, role: 'god' }], total: 1, limit: 50, offset: 0 });
  await assert.rejects(api.adminListUsers(), (e) => e.kind === 'invalid_response');
  let sent;
  globalThis.fetch = async (url, init) => { sent = { url, method: init.method, data: JSON.parse(init.body) }; return json(200, { user: { user_id: USER.userId, email: USER.email, role: 'admin' } }); };
  await api.adminUpdateUser(USER.userId, { role: 'admin' });
  assert.deepEqual(sent, { url: `${API}/api/admin/users/${USER.userId}`, method: 'PATCH', data: { role: 'admin' } });
  await api.adminUpdateUser(USER.userId, { isActive: false });
  assert.deepEqual(sent.data, { is_active: false });
  globalThis.fetch = async () => json(200, { users: { total: 1 } });
  await assert.rejects(api.adminMetrics(), (e) => e.kind === 'invalid_response');
});

test('error text: the new codes have fixed titles and hints, and nothing from the response is echoed beyond its message', () => {
  const make = (code, status, details) => new api.ApiError('http', 'msg', { status, code, details });
  assert.equal(describeError(make('unauthorized', 401, {})).title, 'Sign in required');
  assert.equal(describeError(make('invalid_credentials', 401, {})).title, 'Sign-in failed');
  assert.match(describeError(make('forbidden', 403, { reason: 'admin_required' })).detail, /administrator/i);
  assert.match(describeError(make('forbidden', 403, { reason: 'registration_closed' })).detail, /administrator/i);
  assert.match(describeError(make('conflict', 409, { reason: 'last_admin' })).detail, /at least one active administrator/);
  assert.match(describeError(make('conflict', 409, { reason: 'email_taken' })).detail, /already exists/);
  assert.equal(describeError(make('email_not_configured', 501, {})).title, 'Password reset is not set up');
});

test('mock mode: every account call refuses, nothing is simulated', async () => {
  reset();
  globalThis.location = { search: '?mode=mock', origin: PAGE, href: `${PAGE}/?mode=mock` };
  let called = false;
  globalThis.fetch = async () => { called = true; return json(200, {}); };
  await assert.rejects(api.login('a@example.com', 'xxxxxxxxxxxx'), (e) => e.code === 'accounts_unavailable_in_mock');
  await assert.rejects(api.adminMetrics(), (e) => e.code === 'accounts_unavailable_in_mock');
  assert.equal((await api.getAuthConfig()).mode, 'off');
  assert.equal(called, false);
  globalThis.location = { search: '?mode=live&api=http://127.0.0.1:9000', origin: PAGE, href: `${PAGE}/` };
});

test('session generation: changes on every sign-in and sign-out, not on a no-op sign-out', () => {
  reset();
  const g0 = session.sessionGeneration();
  session.endSession('signed-out'); // nobody signed in
  assert.equal(session.sessionGeneration(), g0);
  signIn();
  const g1 = session.sessionGeneration();
  assert.notEqual(g1, g0);
  session.endSession('signed-out');
  assert.notEqual(session.sessionGeneration(), g1);
});

test('loadAnalysis: an answer that arrives after sign-out is discarded and not remembered', async () => {
  reset();
  signIn();
  const stateMod = await import('../../js/state.js');
  stateMod.forgetLast();
  let release;
  const held = new Promise((r) => { release = r; });
  const fixture = JSON.parse(readFileSync(new URL('../../mock/mock-dmesg.json', import.meta.url), 'utf8'));
  globalThis.fetch = async () => { await held; return json(200, fixture); };
  const pending = stateMod.loadAnalysis('a'.repeat(32)).catch((e) => e);
  session.endSession('signed-out'); // someone signs out while it is loading
  release();
  const outcome = await pending;
  assert.ok(!(outcome instanceof Error), String(outcome));
  assert.equal(stateMod.state.current, null);
  assert.equal(stateMod.lastAnalysisId(), null);
});

test('request: a late 401 for the PREVIOUS person\'s token does not end the next person\'s session', async () => {
  reset();
  signIn();
  const reasons = [];
  session.onSessionChange((_s, reason) => reasons.push(reason));
  let answer;
  globalThis.fetch = () => new Promise((resolve) => { answer = resolve; }); // the request is on its way, carrying the first token
  const pending = api.listResults();
  const settled = assert.rejects(pending, (e) => e.status === 401);
  session.endSession('signed-out');
  session.startSession({ token: 'another-persons-token-0123456789abcdefghij', expiresAt: Date.now() + 3600_000, user: { ...USER, email: 'bob@example.com' } }, API);
  answer(envelope(401, 'unauthorized', 'Sign in to use this endpoint.')); // the server no longer knows the first token
  await settled;
  assert.equal(session.currentUser()?.email, 'bob@example.com');
  assert.deepEqual(reasons, ['signed-out', 'signed-in']);
  // and the normal case still works: a 401 for the CURRENT token ends the session
  globalThis.fetch = async () => envelope(401, 'unauthorized', 'Sign in to use this endpoint.');
  await assert.rejects(api.listResults(), (e) => e.status === 401);
  assert.equal(session.currentUser(), null);
});
