// History view: the analyses the backend has saved (GET /api/results), with
// Open, Download report and Delete (DELETE /api/results/{id}) per row.
//
// - The list always comes from the backend (live) or from the labelled recorded
//   samples (mock). Nothing is remembered in the browser.
// - Open reuses loadAnalysis(id) and goes to the dashboard, so the existing
//   views show the findings, entries, charts and report.
// - Delete asks for confirmation inline, calls the API, then reloads the list.

import { ALREADY_GONE_MESSAGE, HISTORY_PAGE_SIZE, deleteResult, getReport, listResults } from './api.js';
import { durationText, historyRow, pageInfo } from './model.js';
import { MOCK_BANNER, downloadName } from './reports.js';
import { forgetLast, lastAnalysisId, loadAnalysis, state } from './state.js';
import { appendNodes, button, clear, describeError, downloadText, formatDateTime, h, originBadge, redactionBadge, stateBox } from './ui.js';
import { accountsRequired } from './session.js';

// State of the current visit. loadAnalysis() and forgetLast() notify the whole app, which
// re-renders the current view; so this view keeps its state while the visit lasts and always
// draws into `root`, the element of the latest render.
let root = null;
let visiting = false; // true from the first render until the user leaves #/history
let phase = 'loading'; // 'loading' | 'data' | 'error'
let lastData = null; // last list answer, so actions can redraw without refetching
let lastError = null;
let offset = 0; // current page, kept while the user moves between sections
let confirmingId = null; // row showing "Delete this analysis? Delete / Cancel"
let busy = null; // { id, action: 'open' | 'download' | 'delete' }
let notice = null; // { kind: 'success' | 'warn' | 'error', text }
let loadToken = 0; // answers of superseded loads are ignored

window.addEventListener('hashchange', () => {
  if (!/^#\/?history(\b|$)/.test(location.hash)) visiting = false;
});

/**
 * Forget everything about the last visit. Called whenever the person using the page changes (sign-in, sign-out,
 * expiry): the list, page, notices and any answer still on its way belong to the earlier person.
 */
export function resetHistory() {
  loadToken += 1; // an answer that is still on its way is ignored
  visiting = false;
  phase = 'loading';
  lastData = null;
  lastError = null;
  offset = 0;
  confirmingId = null;
  busy = null;
  notice = null;
  pendingFocus = null;
}

export function renderHistory(container) {
  clear(container);
  root = h('div', { id: 'history' });
  appendNodes(container, h('h1', { class: 'view-title', text: 'Analysis history' }), root);
  if (visiting) {
    paint(); // a re-render in the middle of a visit: keep notices, busy rows and the loaded list
    return;
  }
  visiting = true;
  confirmingId = null;
  busy = null;
  notice = null;
  load();
}

function paint() {
  if (phase === 'data') draw();
  else if (phase === 'error') drawError(lastError);
  else {
    clear(root);
    appendNodes(root, stateBox({ kind: 'loading', title: 'Loading saved analyses…' }));
  }
}

async function load() {
  const mine = ++loadToken;
  phase = 'loading';
  paint();
  try {
    let data = await listResults({ limit: HISTORY_PAGE_SIZE, offset });
    // Deleting the last row of a page leaves it empty: go back to the last page that has rows.
    if (data.items.length === 0 && data.total > 0 && data.offset > 0) {
      offset = pageInfo(data).lastOffset;
      data = await listResults({ limit: HISTORY_PAGE_SIZE, offset });
    }
    if (mine !== loadToken) return;
    offset = data.offset;
    lastData = data;
    phase = 'data';
  } catch (error) {
    if (mine !== loadToken) return;
    lastData = null;
    lastError = error;
    phase = 'error';
  }
  if (root.isConnected) paint();
}

// ---- Keyboard focus across redraws ---------------------------------------------------
// draw() and drawError() rebuild the list, which would drop focus to <body>. A handler may name where
// focus should land (pendingFocus: selector or list of selectors, first usable wins); otherwise the
// control that had focus is found again by its id, or by its row and data-action.

let pendingFocus = null;

function focusKey() {
  const active = document.activeElement;
  if (!active || !root.contains(active)) return null;
  if (active.id) return `#${active.id}`;
  const action = active.dataset?.action;
  const rowId = active.closest('tr')?.dataset?.id;
  if (!action) return null;
  return `${rowId ? `tr[data-id="${CSS.escape(rowId)}"] ` : ''}[data-action="${action}"]`;
}

function applyFocus(wanted) {
  const choices = [].concat(wanted ?? []);
  for (const selector of choices) {
    const el = root.querySelector(selector) ?? (selector === 'h1' ? root.parentElement?.querySelector('h1') : null);
    if (el && !el.disabled) {
      if (!el.matches('button, a, input, select, textarea') && !el.hasAttribute('tabindex')) el.setAttribute('tabindex', '-1');
      el.focus();
      return;
    }
  }
}

function drawError(error) {
  const { title, text, detail } = describeError(error);
  const wanted = pendingFocus ?? focusKey();
  pendingFocus = null;
  clear(root);
  appendNodes(
    root,
    stateBox({
      kind: 'error',
      title,
      text,
      detail,
      actions: [button('Retry', { kind: 'primary', id: 'history-retry', onClick: () => { pendingFocus = ['#history-retry', 'h1']; load(); } }), h('a', { class: 'btn btn-secondary', href: '#/upload', text: 'Upload a log' })],
    }),
  );
  applyFocus(wanted);
}

function noticeBox() {
  if (!notice) return null;
  return h('div', { class: `notice notice-${notice.kind}`, id: 'history-notice', tabindex: '-1', role: notice.kind === 'error' ? 'alert' : 'status', text: notice.text });
}

function draw() {
  const data = lastData;
  if (!data) return;
  const rows = data.items.map(historyRow);
  const info = pageInfo(data);
  const ttl = data.origin === 'live' ? durationText(state.limits?.resultTtlSeconds) : null;
  const wanted = pendingFocus ?? focusKey();
  pendingFocus = null;
  clear(root);

  appendNodes(
    root,
    h(
      'div',
      { class: 'view-sub' },
      originBadge(data.origin),
      h('span', { class: 'muted', id: 'history-range', text: info.total ? `Showing ${info.from}–${info.to} of ${info.total}` : 'Nothing saved' }),
      button('Refresh', {
        id: 'history-refresh',
        onClick: () => {
          notice = null;
          confirmingId = null;
          pendingFocus = ['#history-refresh', 'h1'];
          load();
        },
      }),
    ),
    data.origin === 'mock'
      ? h('div', {
          class: 'mock-note',
          id: 'history-mock-note',
          text: 'MOCK DATA: this list is built from bundled recorded samples, not from a real backend. Deleting a row here only hides that sample on this page and changes nothing on any backend.',
        })
      : null,
    noticeBox(),
    data.origin === 'live'
      ? h(
          'p',
          { class: 'notice notice-privacy', id: 'history-privacy', role: 'note' },
          h('strong', { text: 'Saved by the backend, not by this browser. ' }),
          accountsRequired()
            ? 'Delete removes the saved analysis, its findings and its report from the backend for good. These analyses belong to your account: other users, and administrators too, cannot see them. Analyses uploaded without MAC masking are saved with real MAC addresses.'
            : 'Delete removes the saved analysis, its findings and its report from the backend for good. Anyone who can reach this backend can see, open and delete these analyses (this backend has no sign-in), and analyses uploaded without MAC masking are saved with real MAC addresses.',
        )
      : null,
    ttl ? h('p', { class: 'muted small', id: 'history-retention', text: `The backend keeps each analysis for about ${ttl}, then it expires.` }) : null,
    rows.length === 0
      ? stateBox({
          kind: 'empty',
          title: 'No saved analyses yet',
          text: 'Analyses you run appear here until they expire or you delete them.',
          actions: [h('a', { class: 'btn btn-primary', href: '#/upload', text: 'Upload a log' })],
        })
      : table(rows, data.origin),
    info.hasPrev || info.hasNext ? pager(data, info) : null,
  );
  applyFocus(wanted);
}

function table(rows, origin) {
  const head = ['File', 'Analysed', 'Entries', 'Errors', 'Warnings', 'Findings', 'MAC addresses', 'Actions'];
  return h(
    'div',
    { class: 'table-wrap' },
    h(
      'table',
      { class: 'table history-table', id: 'history-table' },
      h('thead', {}, h('tr', {}, head.map((label) => h('th', { scope: 'col', text: label })))),
      h('tbody', {}, rows.map((r) => row(r, origin))),
    ),
  );
}

function row(r, origin) {
  const working = busy?.id === r.id ? busy.action : null;
  return h(
    'tr',
    { dataset: { id: r.id } },
    h('td', { class: 'history-file', 'data-label': 'File' }, h('span', { text: r.source, title: r.source })),
    h(
      'td',
      { 'data-label': 'Analysed' },
      h(
        'div',
        {},
        h('div', { text: formatDateTime(r.generatedAt) }),
        r.expiresAt ? h('div', { class: 'muted small', text: `Expires ${formatDateTime(r.expiresAt)}` }) : null,
      ),
    ),
    h('td', { class: 'num', 'data-label': 'Entries', text: String(r.total) }),
    h('td', { class: `num${r.errors ? ' error-text' : ''}`, 'data-label': 'Errors', text: String(r.errors) }),
    h('td', { class: 'num', 'data-label': 'Warnings', text: String(r.warnings) }),
    h('td', { class: 'num', 'data-label': 'Findings', text: String(r.findings) }),
    h('td', { 'data-label': 'MAC addresses' }, redactionBadge({ redacted: r.redacted })),
    h('td', { class: 'history-actions' }, actions(r, origin, working)),
  );
}

function actions(r, origin, working) {
  const locked = busy !== null; // one action at a time
  if (confirmingId === r.id) {
    return h(
      'div',
      { class: 'confirm-row', role: 'group', 'aria-label': `Confirm deleting ${r.source}` },
      h('span', { class: 'confirm-text', text: 'Delete this analysis?' }),
      origin === 'live' ? h('span', { class: 'confirm-note muted small', text: 'It is removed from the backend for good.' }) : null,
      h('button', { class: 'btn btn-danger btn-sm', type: 'button', dataset: { action: 'confirm-delete' }, disabled: locked, onClick: () => deleteRow(r), text: working === 'delete' ? 'Deleting…' : 'Delete' }),
      h('button', { class: 'btn btn-secondary btn-sm', type: 'button', dataset: { action: 'cancel-delete' }, disabled: locked, onClick: () => { confirmingId = null; pendingFocus = `tr[data-id="${CSS.escape(r.id)}"] [data-action="delete"]`; draw(); }, text: 'Cancel' }),
    );
  }
  return h(
    'div',
    { class: 'row-actions' },
    h('button', { class: 'btn btn-primary btn-sm', type: 'button', dataset: { action: 'open' }, disabled: locked, onClick: () => openRow(r), text: working === 'open' ? 'Opening…' : 'Open' }),
    h('button', {
      class: 'btn btn-secondary btn-sm',
      type: 'button',
      dataset: { action: 'download' },
      disabled: locked || !r.report.available,
      title: r.report.available ? 'Download the Markdown report' : 'No report is available for this analysis',
      onClick: () => downloadRow(r, origin),
      text: working === 'download' ? 'Downloading…' : 'Download report',
    }),
    h('button', { class: 'btn btn-danger-outline btn-sm', type: 'button', dataset: { action: 'delete' }, disabled: locked, onClick: () => { confirmingId = r.id; notice = null; pendingFocus = `tr[data-id="${CSS.escape(r.id)}"] [data-action="cancel-delete"]`; draw(); }, text: 'Delete' }),
  );
}

function pager(data, info) {
  const pages = Math.max(1, Math.ceil(info.total / data.limit));
  const page = Math.floor(data.offset / data.limit) + 1;
  const go = (to, id, other) => () => {
    pendingFocus = [`#${id}`, `#${other}`, 'h1'];
    offset = to;
    notice = null;
    confirmingId = null;
    load();
  };
  return h(
    'nav',
    { class: 'pager', 'aria-label': 'History pages' },
    button('Previous', { id: 'history-prev', disabled: !info.hasPrev, onClick: go(info.prevOffset, 'history-prev', 'history-next') }),
    h('span', { class: 'muted small', id: 'history-page', text: `Page ${page} of ${pages}` }),
    button('Next', { id: 'history-next', disabled: !info.hasNext, onClick: go(info.nextOffset, 'history-next', 'history-prev') }),
  );
}

// ---- Row actions --------------------------------------------------------------------

/** The analysis is gone from the backend: say so and refresh the list. */
function gone(message) {
  notice = { kind: 'warn', text: message };
  confirmingId = null;
  busy = null;
  return load();
}

async function openRow(r) {
  busy = { id: r.id, action: 'open' };
  notice = null;
  draw();
  try {
    await loadAnalysis(r.id);
    location.hash = '#/dashboard';
  } catch (error) {
    if (error.code === 'not_found') {
      await gone(`${describeError(error).text} The list was refreshed.`);
      return;
    }
    busy = null;
    notice = { kind: 'error', text: `Could not open it: ${describeError(error).text}` };
    draw();
  }
}

async function downloadRow(r, origin) {
  busy = { id: r.id, action: 'download' };
  notice = null;
  draw();
  try {
    const report = await getReport(r.id, { reportUrl: r.report.url, fallbackFilename: r.report.filename });
    const name = downloadName({ origin: report.origin }, report.filename, `bluetooth-report-${r.id.slice(0, 8)}.md`, '.md');
    downloadText(name, report.origin === 'mock' ? MOCK_BANNER + report.text : report.text, 'text/markdown');
    notice = { kind: 'success', text: `Report downloaded: ${name}` };
  } catch (error) {
    if (error.code === 'not_found') {
      await gone(`${describeError(error).text} The list was refreshed.`);
      return;
    }
    notice = { kind: 'error', text: `Could not download the report: ${describeError(error).text}` };
  }
  busy = null;
  draw();
}

/** The deleted analysis must not stay open or be reopened from "last analysis". */
function dropIfCurrent(id) {
  if (state.current?.id === id || lastAnalysisId() === id) forgetLast();
}

async function deleteRow(r) {
  busy = { id: r.id, action: 'delete' };
  draw();
  try {
    const result = await deleteResult(r.id);
    dropIfCurrent(r.id);
    notice = result.simulated
      ? { kind: 'warn', text: `MOCK: "${r.source}" was hidden from this demo list only. Nothing on the backend was changed.` }
      : { kind: 'success', text: `Deleted "${r.source}".` };
  } catch (error) {
    if (error.code === 'not_found') {
      dropIfCurrent(r.id);
      await gone(`${ALREADY_GONE_MESSAGE} The list was refreshed.`);
      return;
    }
    notice = { kind: 'error', text: `Could not delete "${r.source}": ${describeError(error).text}` };
  }
  busy = null;
  confirmingId = null;
  pendingFocus = ['#history-notice', 'h1']; // the row is gone: land on the result message
  await load();
}
