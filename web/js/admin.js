// Administrator page: usage metrics and account management.
// Built only against the real admin API (contract section 3.7): nothing here is mocked, and the page
// is unreachable in mock mode. The role check below is a convenience; the backend enforces it
// (403 forbidden, details.reason admin_required).

import { ADMIN_PAGE_SIZE, adminCreateUser, adminDeleteUser, adminListUsers, adminMetrics, adminUpdateUser } from './api.js';
import { getConfig } from './config.js';
import { currentUser, getAuthSettings } from './session.js';
import { displayName } from './safe.js';
import { appendNodes, button, clear, describeError, formatBytes, formatDateTime, h, stateBox } from './ui.js';

let root = null;
let offset = 0;
let users = null; // last list answer
let metrics = null;
let loadError = null;
let metricsError = null;
let busyId = null;
let confirmingId = null;
let notice = null; // {kind: 'success'|'error', text}
let token = 0;

export function renderAdmin(container) {
  clear(container);
  appendNodes(container, h('h1', { class: 'view-title', text: 'Administration' }));
  if (getConfig().mode === 'mock') {
    appendNodes(container, stateBox({ kind: 'empty', title: 'Administration needs a real backend', text: 'Mock mode has no accounts and nothing here is simulated. Switch to Live mode in Settings.' }));
    return;
  }
  const user = currentUser();
  if (!user || user.role !== 'admin') {
    appendNodes(container, stateBox({ kind: 'empty', title: 'Administrators only', text: 'Your account does not have the administrator role.' }));
    return;
  }
  root = h('div', { id: 'admin' });
  appendNodes(container, root);
  users = null;
  metrics = null;
  confirmingId = null;
  notice = null;
  offset = 0;
  load();
}

async function load() {
  const mine = ++token;
  clear(root);
  appendNodes(root, stateBox({ kind: 'loading', title: 'Loading accounts…' }));
  loadError = null;
  metricsError = null;
  const [list, stats] = await Promise.allSettled([adminListUsers({ limit: ADMIN_PAGE_SIZE, offset }), adminMetrics()]);
  if (mine !== token || !root.isConnected) return;
  if (list.status === 'fulfilled') users = list.value;
  else loadError = list.reason;
  if (stats.status === 'fulfilled') metrics = stats.value;
  else metricsError = stats.reason;
  draw();
}

function errorBox(error, retryId, retry) {
  const { title, text, detail } = describeError(error);
  return stateBox({ kind: 'error', title, text, detail, actions: [button('Retry', { kind: 'primary', id: retryId, onClick: retry })] });
}

function metricsPanel() {
  if (metricsError) return h('section', { class: 'panel' }, h('h2', { text: 'Usage' }), errorBox(metricsError, 'metrics-retry', load));
  if (!metrics) return null;
  const n = (v) => Number(v).toLocaleString('en-US');
  const stat = (label, value) => h('div', { class: 'stat-card tone-info' }, h('div', { class: 'stat-value', text: n(value) }), h('div', { class: 'stat-label', text: label }));
  const events = (map) => Object.entries(map).sort(([a], [b]) => a.localeCompare(b));
  const eventTable = (title, map) => h('table', { class: 'table small' }, h('caption', { text: title }), h('thead', {}, h('tr', {}, h('th', { scope: 'col', text: 'Event' }), h('th', { scope: 'col', text: 'Count' }))),
    h('tbody', {}, events(map).length ? events(map).map(([k, v]) => h('tr', {}, h('td', { text: displayName(k) }), h('td', { class: 'num', text: n(v) }))) : h('tr', {}, h('td', { colspan: '2', text: 'No events' }))));
  return h('section', { class: 'panel', id: 'admin-metrics' }, h('h2', { text: 'Usage' }),
    h('div', { class: 'stat-grid' }, stat('Accounts', metrics.users.total), stat('Active', metrics.users.active), stat('Disabled', metrics.users.disabled), stat('Administrators', metrics.users.admins), stat('Locked now', metrics.users.locked),
      stat('Signed in, 24 h', metrics.users.logged_in_last_24h), stat('Active sessions', metrics.sessions.active), stat('Analyses stored', metrics.analyses.stored), stat('Stored without owner', metrics.analyses.stored_without_owner)),
    h('p', { class: 'muted small', text: `Counts only: no emails, file names or log content. ${formatBytes(metrics.analyses.stored_bytes_analysed)} of logs analysed in stored results.${metrics.generatedAt ? ` Updated ${formatDateTime(metrics.generatedAt)}.` : ''}` }),
    h('div', { class: 'two-col' }, eventTable('Last 24 hours', metrics.events24h), eventTable('Last 7 days', metrics.events7d)));
}

function createForm() {
  const settings = getAuthSettings();
  const email = h('input', { id: 'new-email', class: 'input', type: 'email', autocomplete: 'off', required: true, maxlength: 320 });
  const password = h('input', { id: 'new-password', class: 'input', type: 'password', autocomplete: 'new-password', required: true, maxlength: settings.passwordMax, 'aria-describedby': 'new-password-hint' });
  const role = h('select', { id: 'new-role', class: 'input' }, h('option', { value: 'user', text: 'User' }), h('option', { value: 'admin', text: 'Administrator' }));
  const error = h('p', { id: 'create-error', class: 'notice notice-error', role: 'alert', tabindex: '-1', hidden: true });
  const submit = button('Create account', { kind: 'primary', id: 'create-submit', type: 'submit' });
  let busy = false;
  const el = h('form', { id: 'create-form', class: 'auth-form', novalidate: true }, error,
    h('div', { class: 'field' }, h('label', { for: 'new-email', text: 'Email' }), email),
    h('div', { class: 'field' }, h('label', { for: 'new-password', text: 'Initial password' }), password, h('p', { id: 'new-password-hint', class: 'muted small', text: `${settings.passwordMin} to ${settings.passwordMax} characters. Share it securely; the person should change it after signing in.` })),
    h('div', { class: 'field' }, h('label', { for: 'new-role', text: 'Role' }), role),
    h('div', { class: 'state-actions' }, submit));
  el.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (busy) return;
    error.hidden = true;
    if (!email.value.includes('@') || password.value.length < settings.passwordMin) {
      error.textContent = !email.value.includes('@') ? 'Enter an email address.' : `The password needs at least ${settings.passwordMin} characters.`;
      error.hidden = false;
      error.focus();
      return;
    }
    busy = true;
    submit.disabled = true;
    submit.textContent = 'Creating…';
    try {
      const made = await adminCreateUser({ email: email.value.trim(), password: password.value, role: role.value });
      notice = { kind: 'success', text: `Created ${made.role === 'admin' ? 'administrator' : 'user'} account ${displayName(made.email)}.` };
      await reload('#admin-notice');
    } catch (err) {
      const { title, text, detail } = describeError(err);
      error.textContent = `${title}. ${text}${detail ? ` ${detail}` : ''}`;
      error.hidden = false;
      error.focus();
      busy = false;
      submit.disabled = false;
      submit.textContent = 'Create account';
    }
  });
  return el;
}

async function reload(focusSelector) {
  const mine = ++token;
  try {
    users = await adminListUsers({ limit: ADMIN_PAGE_SIZE, offset });
    loadError = null;
    metrics = await adminMetrics().catch((e) => { metricsError = e; return metrics; });
  } catch (error) {
    if (mine !== token) return;
    loadError = error;
  }
  if (mine !== token || !root?.isConnected) return;
  draw(focusSelector);
}

function rowActions(u, self) {
  const working = busyId === u.userId;
  if (confirmingId === u.userId) {
    return h('div', { class: 'confirm-row', role: 'group', 'aria-label': `Confirm deleting ${displayName(u.email)}` },
      h('span', { class: 'confirm-text', text: 'Delete this account?' }),
      h('span', { class: 'confirm-note muted small', text: 'Its saved analyses are deleted too.' }),
      h('button', { class: 'btn btn-danger btn-sm', type: 'button', dataset: { action: 'confirm-delete' }, disabled: working, onClick: () => act(u, 'delete'), text: working ? 'Deleting…' : 'Delete' }),
      h('button', { class: 'btn btn-secondary btn-sm', type: 'button', dataset: { action: 'cancel-delete' }, disabled: working, onClick: () => { confirmingId = null; draw(`tr[data-id="${u.userId}"] [data-action="delete"]`); }, text: 'Cancel' }));
  }
  const btn = (action, label, kind = 'secondary') => h('button', { class: `btn btn-${kind} btn-sm`, type: 'button', dataset: { action }, disabled: working || self, title: self ? 'You cannot change your own account here' : null, onClick: () => (action === 'delete' ? (confirmingId = u.userId, notice = null, draw('[data-action="cancel-delete"]')) : act(u, action)), text: working && action !== 'delete' ? 'Saving…' : label });
  return h('div', { class: 'row-actions' }, btn('role', u.role === 'admin' ? 'Make user' : 'Make admin'), btn('active', u.isActive ? 'Disable' : 'Enable'), btn('delete', 'Delete', 'danger-outline'));
}

async function act(u, action) {
  busyId = u.userId;
  notice = null;
  draw();
  try {
    if (action === 'delete') {
      await adminDeleteUser(u.userId);
      confirmingId = null;
      notice = { kind: 'success', text: `Deleted ${displayName(u.email)} and their saved analyses.` };
    } else if (action === 'role') {
      await adminUpdateUser(u.userId, { role: u.role === 'admin' ? 'user' : 'admin' });
      notice = { kind: 'success', text: `${displayName(u.email)} is now ${u.role === 'admin' ? 'a user' : 'an administrator'}.` };
    } else {
      await adminUpdateUser(u.userId, { isActive: !u.isActive });
      notice = { kind: 'success', text: `${displayName(u.email)} is now ${u.isActive ? 'disabled' : 'enabled'}.` };
    }
  } catch (error) {
    confirmingId = null;
    notice = { kind: 'error', text: `Could not change ${displayName(u.email)}: ${describeError(error).text}${describeError(error).detail ? ` ${describeError(error).detail}` : ''}` };
  }
  busyId = null;
  await reload('#admin-notice');
}

function draw(focusSelector) {
  const wasFocused = document.activeElement && root.contains(document.activeElement) && document.activeElement.id ? `#${document.activeElement.id}` : null;
  clear(root);
  const me = currentUser();
  appendNodes(root, notice ? h('p', { class: `notice notice-${notice.kind}`, id: 'admin-notice', role: notice.kind === 'error' ? 'alert' : 'status', tabindex: '-1', text: notice.text }) : null, metricsPanel());

  if (loadError) {
    appendNodes(root, h('section', { class: 'panel' }, h('h2', { text: 'Accounts' }), errorBox(loadError, 'admin-retry', load)));
  } else if (users) {
    const pages = Math.max(1, Math.ceil(users.total / users.limit));
    const page = Math.floor(users.offset / users.limit) + 1;
    const go = (to, id, other) => () => { offset = to; confirmingId = null; notice = null; load().then(() => (root.querySelector(`#${id}:not(:disabled)`) ?? root.querySelector(`#${other}:not(:disabled)`) ?? root.querySelector('#admin-users'))?.focus()); };
    const rows = users.items.map((u) => {
      const self = me?.userId === u.userId;
      return h('tr', { dataset: { id: u.userId } },
        h('td', {}, h('span', { text: displayName(u.email) }), self ? h('span', { class: 'muted small', text: ' (you)' }) : null),
        h('td', {}, h('span', { class: `badge${u.role === 'admin' ? ' sev-info' : ''}`, text: u.role === 'admin' ? 'Administrator' : 'User' })),
        h('td', { text: u.isActive ? (u.locked ? 'Active, locked' : 'Active') : 'Disabled' }),
        h('td', { class: 'num', text: String(u.analysesStored) }),
        h('td', { text: u.lastLoginAt ? formatDateTime(u.lastLoginAt) : 'Never' }),
        h('td', {}, rowActions(u, self)));
    });
    appendNodes(root, h('section', { class: 'panel' }, h('h2', { text: 'Accounts' }),
      h('p', { class: 'muted small', id: 'admin-range', text: users.total ? `Showing ${users.offset + 1}–${users.offset + users.items.length} of ${users.total}` : 'No accounts' }),
      h('div', { class: 'table-wrap' }, h('table', { class: 'table', id: 'admin-users', tabindex: '-1' }, h('thead', {}, h('tr', {}, ['Email', 'Role', 'Status', 'Analyses', 'Last sign-in', 'Actions'].map((c) => h('th', { scope: 'col', text: c })))), h('tbody', {}, rows))),
      users.total > users.limit ? h('nav', { class: 'pager', 'aria-label': 'Account pages' },
        button('Previous', { id: 'admin-prev', disabled: users.offset <= 0, onClick: go(Math.max(0, users.offset - users.limit), 'admin-prev', 'admin-next') }),
        h('span', { class: 'muted small', id: 'admin-page', text: `Page ${page} of ${pages}` }),
        button('Next', { id: 'admin-next', disabled: users.offset + users.limit >= users.total, onClick: go(users.offset + users.limit, 'admin-next', 'admin-prev') })) : null),
      h('section', { class: 'panel' }, h('h2', { text: 'Create an account' }), createForm()));
  }

  const target = focusSelector ?? wasFocused;
  const el = target ? root.querySelector(target) : null;
  if (el && !el.disabled) el.focus();
}
