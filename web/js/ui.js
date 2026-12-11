// Small DOM helpers shared by all views. Everything goes through textContent /
// text nodes, never innerHTML, so log messages can never inject markup.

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
    title ? h('h3', { text: title }) : null,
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

export function describeError(error) {
  if (error && error.name === 'ApiError') {
    return { title: errorTitle(error.kind), text: error.message, detail: error.detail || (error.url ? error.url : undefined) };
  }
  return { title: 'Something went wrong', text: String((error && error.message) || error) };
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

export function downloadText(filename, text, type = 'text/plain') {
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
