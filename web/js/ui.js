// Small DOM helpers shared by all views. Everything goes through textContent /
// text nodes, never innerHTML, so log messages can never inject markup.

import { isSafeDownloadName, messageText } from './safe.js';

export function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value == null || value === false) continue;
    if (key === 'class') el.className = value;
    else if (key === 'text') el.textContent = value;
    else if (key === 'dataset') Object.assign(el.dataset, value);
    else if (key.startsWith('on') && typeof value === 'function') el.addEventListener(key.slice(2).toLowerCase(), value);
    else if (value === true) el.setAttribute(key, '');
    else el.setAttribute(key, String(value));
  }
  for (const child of children.flat()) {
    if (child == null || child === false) continue;
    el.append(child.nodeType ? child : document.createTextNode(String(child)));
  }
  return el;
}

/** Like parent.append(...) but skips null/undefined/false (plain append(null) would print the text "null"). */
export function appendNodes(parent, ...nodes) {
  parent.append(...nodes.flat().filter((n) => n != null && n !== false));
  return parent;
}

export function clear(el) {
  el.replaceChildren();
  return el;
}

export function severityBadge(severity) {
  const label = severity || 'UNKNOWN';
  return h('span', { class: `badge sev-${label.toLowerCase()}`, text: label });
}

export function originBadge(origin) {
  return origin === 'mock'
    ? h('span', { class: 'badge origin-mock', title: 'Bundled sample fixture, not a real analysis', text: 'MOCK DATA' })
    : h('span', { class: 'badge origin-live', title: 'Returned by the backend', text: 'LIVE' });
}

/** Loading / empty / error panel. `actions` is an array of elements. */
export function stateBox({ kind = 'empty', title, text, detail, actions = [] }) {
  return h(
    'div',
    { class: `state-box state-${kind}`, role: kind === 'error' ? 'alert' : 'status' },
    kind === 'loading' ? h('div', { class: 'spinner', 'aria-hidden': 'true' }) : null,
    title ? h('h3', { 'aria-level': '2', text: title }) : null,
    text ? h('p', { text }) : null,
    detail ? h('p', { class: 'state-detail', text: detail }) : null,
    actions.length ? h('div', { class: 'state-actions' }, actions) : null,
  );
}

export function button(label, { onClick, kind = 'secondary', disabled = false, type = 'button', id } = {}) {
  return h('button', { class: `btn btn-${kind}`, type, onClick, disabled, id, text: label });
}

export function formatDateTime(iso) {
  if (!iso) return '—';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return String(iso);
  return date.toLocaleString();
}

export function formatBytes(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

// Titles for the backend's stable error codes (docs/api-contract.md section 5).
// The text shown to the user is always the backend's own error.message.
const CODE_TITLES = {
  missing_file: 'No file received',
  empty_file: 'The file is empty',
  invalid_request: 'The request was not understood',
  file_too_large: 'File too large',
  unsupported_file_content: 'Not a plain-text log',
  not_found: 'Analysis not found',
  history_unavailable: 'History is not available', // set by the frontend when GET /api/results does not exist
  forbidden: 'Request refused by the backend',
  busy: 'The backend is busy',
  request_timeout: 'The upload timed out',
  method_not_allowed: 'Request not allowed',
  internal_error: 'The backend hit an internal error',
  unauthorized: 'Sign in required',
  invalid_credentials: 'Sign-in failed',
  conflict: 'That change is not allowed',
  rate_limited: 'Too many attempts', // 429 (contract section 5)
  invalid_token: 'The reset code is not valid',
  email_not_configured: 'Password reset is not set up',
  accounts_unavailable_in_mock: 'Accounts need a real backend',
};

export function describeError(error) {
  if (error && error.name === 'ApiError') {
    let title = (error.code && CODE_TITLES[error.code]) || errorTitle(error.kind);
    if (error.code === 'not_found') title = 'This analysis has expired';
    let detail = error.detail || undefined;
    if (error.code === 'file_too_large' && Number.isFinite(error.details?.max_bytes)) {
      detail = `The backend accepts files up to ${formatBytes(error.details.max_bytes)}.`;
    }
    if (error.code === 'file_too_large' && Number.isFinite(error.details?.max_lines)) {
      detail = `The backend accepts logs of up to ${error.details.max_lines.toLocaleString('en-US')} lines.`;
    }
    if (error.code === 'request_timeout') {
      // 408 (contract section 5): details.reason is 'idle' (no data arrived) or 'total' (the whole upload took too long);
      // details.timeout_seconds is the limit that was exceeded. Fixed texts; only a number from the response is shown.
      const secs = Number.isFinite(error.details?.timeout_seconds) && error.details.timeout_seconds > 0 ? Math.round(error.details.timeout_seconds) : null;
      const after = ' The log was not analysed or stored. Your file is still selected: check the connection and try again.';
      detail =
        error.details?.reason === 'idle'
          ? `No data reached the backend for ${secs ? `${secs} seconds` : 'a while'}, so the upload was cancelled.${after}`
          : error.details?.reason === 'total'
            ? `Sending the file took longer than ${secs ? `${secs} seconds` : 'the backend allows'}, so the upload was cancelled. A faster connection or a smaller log helps.${after}`
            : `The upload was too slow and the backend cancelled it.${after}`;
    }
    if (error.code === 'busy') {
      // 503 busy: nothing was read or stored; the same upload can simply be sent again.
      // Retry-After is used when the browser may read it (same origin), else the backend's usual 2 s.
      const wait = Number.isFinite(error.retryAfter) ? error.retryAfter : 2;
      const limit = Number.isFinite(error.details?.max_concurrent_uploads) ? ` (the backend handles ${error.details.max_concurrent_uploads} at a time)` : '';
      detail = `Other uploads are being handled${limit}. Your file is still selected and nothing was stored. Try again in about ${wait} second${wait === 1 ? '' : 's'}.`;
    }
    if (error.code === 'rate_limited') {
      // 429: nothing was tried. Retry-After (whole seconds) is shown when the browser may read it (the backend exposes it to allowed origins).
      const wait = Number.isFinite(error.retryAfter) && error.retryAfter > 0 ? Math.round(error.retryAfter) : null;
      detail = wait ? `Too many attempts from this address. Try again in about ${wait} second${wait === 1 ? '' : 's'}.` : 'Too many attempts from this address. Wait a little and try again.';
    }
    if (error.code === 'forbidden') {
      // details.reason is 'host' or 'origin' (contract section 5). Fixed texts; nothing from the response is echoed.
      detail =
        error.details?.reason === 'host'
          ? 'The backend does not answer to this server name. Open the app through localhost, or add the name to BTLA_ALLOWED_HOSTS on the backend.'
          : error.details?.reason === 'origin'
            ? 'The backend does not accept uploads or deletes from this page. Add the page address to BTLA_CORS_ORIGINS on the backend.'
            : error.details?.reason === 'admin_required'
              ? 'Only an administrator can do this.'
              : error.details?.reason === 'registration_closed'
                ? 'This server does not allow new accounts to be created from this page. Ask an administrator for an account.'
                : 'The backend refused this request.';
    }
    if (error.code === 'conflict') {
      detail = error.details?.reason === 'email_taken' ? 'An account with that email already exists.' : error.details?.reason === 'last_admin' ? 'There must always be at least one active administrator.' : undefined;
    }
    if (!detail && error.status && error.kind === 'http') detail = `HTTP ${error.status}${error.code ? ` · ${error.code}` : ''}`;
    // Only the server's address, never the full path: result URLs contain the analysis id.
    if (!detail && error.url && error.kind !== 'http') detail = originOnly(error.url);
    return { title, text: error.message, detail };
  }
  return { title: 'Something went wrong', text: String((error && error.message) || error) };
}

function originOnly(url) {
  try {
    return new URL(url, globalThis.location?.href).origin;
  } catch {
    return undefined;
  }
}

function errorTitle(kind) {
  return (
    {
      network: 'Backend unreachable',
      timeout: 'Backend timed out',
      http: 'Backend returned an error',
      invalid_response: 'Unexpected response from backend',
      bad_request: 'Request could not be sent',
    }[kind] || 'Something went wrong'
  );
}

/** Notes from result.warnings[] (truncated_lines, unrecognised_lines, invalid_utf8, ...). null when none. */
export function warningsBox(view) {
  // 'unredacted' (MACs not masked) is shown by unmaskedNotice(), so it is not listed twice.
  const notes = view.warnings.filter((w) => !(w.code === 'unredacted' && view.redacted === false));
  if (!notes.length) return null;
  return h(
    'div',
    { class: 'notice notice-warn', id: 'upload-warnings', role: 'note' },
    h('strong', { text: notes.length === 1 ? 'Note about this upload' : 'Notes about this upload' }),
    h('ul', {}, notes.map((w) => h('li', { dataset: { code: w.code }, text: w.message }))),
  );
}

/** Visible when the backend returned fewer entries than the log has. null otherwise. */
export function truncationNotice(view, summary) {
  if (!summary) return null;
  return h(
    'div',
    { class: 'notice notice-warn', id: 'truncation-notice', role: 'note' },
    h('strong', { text: `${summary} ` }),
    'This affects only the entries table and the charts built from entries (errors and warnings by source, event timeline). ' +
      'Severity counts, statistics, findings, repeated problems and the report always cover the whole log.',
  );
}

/** Whether MAC addresses were masked in this result. */
export function redactionBadge(view) {
  if (view.redacted === null) return null;
  return view.redacted
    ? h('span', { class: 'badge redact-on', title: 'MAC addresses are shown as <MAC>', text: 'MACs masked' })
    : h('span', { class: 'badge redact-off', title: 'This result contains real MAC addresses. Treat it as sensitive.', text: 'MACs NOT masked' });
}

/**
 * Shown when MAC addresses were NOT masked in this result (the upload asked for
 * redact=false). null when masked or unknown. Contract section 8: such an
 * analysis is stored by the backend with raw MAC addresses too.
 */
export function unmaskedNotice(view) {
  if (view.redacted !== false) return null;
  const backend = view.warnings.find((w) => w.code === 'unredacted' && typeof w.message === 'string' && w.message);
  return h(
    'div',
    { class: 'notice notice-privacy', id: 'unmasked-notice', role: 'note' },
    h('strong', { text: backend ? 'Masking was off. ' : 'MAC addresses are NOT masked in this analysis. ' }),
    // The backend's own wording when it sent the 'unredacted' warning (contract section 4), else ours.
    backend
      ? messageText(backend.message)
      : 'The entries, findings and report show real device addresses, and the backend keeps this analysis with those addresses until it is deleted or expires. Do not share it.',
    ' You can delete it from History.',
  );
}

export function downloadText(filename, text, type = 'text/plain') {
  // Last line of defence: only plain names reach the browser as a download name.
  if (!isSafeDownloadName(filename)) filename = 'bluetooth-download.txt';
  const blob = new Blob([text], { type: `${type};charset=utf-8` });
  const url = URL.createObjectURL(blob);
  const link = h('a', { href: url, download: filename });
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function safeFilePart(text) {
  return String(text || 'analysis').replace(/[^A-Za-z0-9._-]+/g, '_').slice(0, 60);
}
