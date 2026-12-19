// Upload view: pick or drop one log file, validate it, send it to the backend,
// and show the analysis the backend returns.

import { analyze } from './api.js';
import { COMMON_EXTENSIONS, getConfig } from './config.js';
import { adoptResult, maxUploadBytes } from './state.js';
import { sessionGeneration } from './session.js';
import { displayName } from './safe.js';
import { appendNodes, button, clear, describeError, formatBytes, h, originBadge, stateBox } from './ui.js';

/**
 * Client-side checks only; the backend validates again (size while streaming,
 * and the file CONTENT, not its name). The extension is a convenience: an
 * unusual one produces a hint, never a rejection.
 *
 * @param {{name: string, size: number}} file
 * @param {{maxBytes: number}} limits  maxBytes is limits.max_upload_bytes from GET /api/health
 * @returns {{ok: true, hint?: string} | {ok: false, error: string}}
 */
export function validateFile(file, limits) {
  if (!file) return { ok: false, error: 'No file selected.' };
  if (file.size === 0) return { ok: false, error: 'The file is empty.' };
  if (file.size > limits.maxBytes) {
    return { ok: false, error: `The file is ${formatBytes(file.size)}; the backend accepts files up to ${formatBytes(limits.maxBytes)}.` };
  }
  const name = String(file.name || '');
  const dot = name.lastIndexOf('.');
  const ext = dot >= 0 ? name.slice(dot).toLowerCase() : '';
  if (!COMMON_EXTENSIONS.includes(ext)) {
    return {
      ok: true,
      hint: `${ext ? `“${ext}” is not a usual log extension` : 'This file has no extension'} (usual: ${COMMON_EXTENSIONS.join(', ')}). That is fine: the backend checks the file content, and rejects it if it is not a plain-text log.`,
    };
  }
  return { ok: true };
}

// Module-level so the screen survives navigating away and back mid-upload.
const freshLocal = () => ({ file: null, validation: null, phase: 'idle', error: null, redact: true, origin: null });
const local = freshLocal();
let rerender = () => {};

/** Forget the chosen file and any upload outcome (called when someone signs in or out). */
export function resetUpload() {
  Object.assign(local, freshLocal());
}

async function startAnalysis() {
  if (!local.file || local.phase === 'uploading') return;
  local.phase = 'uploading';
  local.error = null;
  const generation = sessionGeneration();
  rerender();
  try {
    const result = await analyze(local.file, { redact: local.redact });
    // Signed out (or someone else signed in) while this uploaded: the answer is not theirs. Drop it.
    if (generation !== sessionGeneration()) return;
    adoptResult(result);
    local.origin = result.origin;
    local.phase = 'done';
  } catch (error) {
    if (generation !== sessionGeneration()) return;
    local.phase = 'error';
    local.error = error;
  }
  // The view is rebuilt: land on the outcome (success message, or Try again) instead of <body>.
  focusAfter = local.phase === 'done' ? ['#upload-success'] : ['#retry-btn'];
  rerender();
}

function pick(file) {
  local.file = file;
  local.validation = validateFile(file, { maxBytes: maxUploadBytes() });
  local.phase = local.validation.ok ? 'ready' : 'error';
  local.error = local.validation.ok ? null : { name: 'ValidationError', message: local.validation.error };
  rerender();
}

// Where keyboard focus should land after the next redraw (selectors, first usable wins). Without it,
// the control that had focus is found again by its id.
let focusAfter = null;

export function renderUpload(container) {
  // An upload finishing after the user left this page (for example a 401 sent them to the sign-in page)
  // must not paint the upload view over whatever is on screen now.
  rerender = () => {
    if (container.dataset.route === 'upload') renderUpload(container);
  };
  const hadFocus = document.activeElement && container.contains(document.activeElement) ? document.activeElement.id : '';
  const wanted = focusAfter ?? (hadFocus ? [`#${hadFocus}`] : []);
  focusAfter = null;
  clear(container);
  const busy = local.phase === 'uploading';
  const { mode } = getConfig();

  const input = h('input', {
    type: 'file',
    id: 'file-input',
    class: 'visually-hidden',
    disabled: busy,
    onChange: (event) => {
      const [file] = event.target.files;
      if (file) pick(file);
    },
  });

  const zone = h(
    'label',
    {
      class: `dropzone${busy ? ' is-busy' : ''}`,
      for: 'file-input',
      id: 'dropzone',
      onDragover: (event) => {
        event.preventDefault();
        if (!busy) zone.classList.add('is-over');
      },
      onDragleave: () => zone.classList.remove('is-over'),
      onDrop: (event) => {
        event.preventDefault();
        zone.classList.remove('is-over');
        if (busy) return;
        const files = [...(event.dataTransfer?.files ?? [])];
        if (files.length !== 1) {
          local.file = null;
          local.phase = 'error';
          local.error = { name: 'ValidationError', message: 'Please drop exactly one log file.' };
          rerender();
          return;
        }
        pick(files[0]);
      },
    },
    h('strong', { text: local.file ? 'Choose a different file' : 'Drag a log file here, or click to browse' }),
    h('span', { class: 'muted', id: 'limit-hint', text: `Plain-text UTF-8 logs, up to ${formatBytes(maxUploadBytes())}` }),
  );

  appendNodes(container,
    h('h1', { class: 'view-title', text: 'Upload log' }),
    mode === 'mock'
      ? h('p', { class: 'mock-note', text: 'Mock mode: the file is NOT sent anywhere and its contents are ignored. A recorded sample analysis (real backend output from an earlier run) is returned instead: a file name containing “large” gives a truncated sample with upload warnings, “json” the journal JSON sample, “dmesg” the dmesg sample, anything else the journal sample. Switch to live mode in Settings to analyse the file with the backend.' })
      : null,
    h('section', { class: 'panel' }, input, zone),
  );

  const panel = container.querySelector('.panel');

  if (local.file) {
    panel.append(
      h(
        'div',
        { class: 'file-info', id: 'file-info' },
        h('span', { class: 'file-name', title: displayName(local.file.name), text: displayName(local.file.name) }),
        h('span', { class: 'muted', text: formatBytes(local.file.size) }),
      ),
    );
  }

  if (local.validation?.ok && local.validation.hint && local.phase !== 'done') {
    panel.append(h('p', { class: 'muted small', id: 'extension-hint', text: local.validation.hint }));
  }

  if (local.phase === 'error' && local.error) {
    const { title, text, detail } = describeError(local.error);
    panel.append(
      stateBox({
        kind: 'error',
        title: local.error.name === 'ValidationError' ? 'Cannot analyse this file' : title,
        text,
        detail,
        actions: local.validation?.ok ? [button('Try again', { kind: 'primary', id: 'retry-btn', onClick: startAnalysis })] : [],
      }),
    );
  }

  if (busy) {
    panel.append(
      stateBox({
        kind: 'loading',
        title: mode === 'mock' ? 'Preparing mock analysis…' : 'Uploading and analysing…',
        text: 'Large logs can take a while. Keep this tab open.',
      }),
    );
  }

  if (local.phase === 'done') {
    panel.append(
      h(
        'div',
        { class: 'state-box state-success', role: 'status', id: 'upload-success', tabindex: '-1' },
        h('h3', { 'aria-level': '2', text: 'Analysis complete' }),
        originBadge(local.origin),
        h(
          'div',
          { class: 'state-actions' },
          h('a', { class: 'btn btn-primary', href: '#/dashboard', text: 'Open dashboard' }),
          h('a', { class: 'btn btn-secondary', href: '#/diagnostics', text: 'View diagnostics' }),
          h('a', { class: 'btn btn-secondary', href: '#/results', text: 'Browse entries' }),
          h('a', { class: 'btn btn-secondary', href: '#/history', id: 'view-history', text: 'View history' }),
        ),
      ),
    );
  }

  const redactNote = h('div', { id: 'redact-note' });
  const paintRedactNote = () => {
    clear(redactNote);
    redactNote.append(
      local.redact
        ? h('p', { class: 'muted small', id: 'redact-help', text: 'MAC addresses are shown as <MAC> in the results and the report. The uploaded file name is always masked.' })
        : h(
            'p',
            { class: 'notice notice-privacy', id: 'redact-warning', role: 'alert' },
            h('strong', { text: 'Masking is off. ' }),
            'The results and the report will contain real MAC addresses, and the backend will save them that way until you delete the analysis (History). Do not share them.',
          ),
    );
  };
  paintRedactNote();
  const canStart = local.phase === 'ready' || (local.phase === 'error' && local.validation?.ok);
  panel.append(
    h(
      'div',
      { class: 'upload-actions' },
      h(
        'div',
        {},
        h(
          'label',
          { class: 'check' },
          h('input', {
            type: 'checkbox',
            id: 'redact',
            checked: local.redact,
            disabled: busy,
            onChange: (event) => {
              local.redact = event.target.checked;
              paintRedactNote(); // swap the help text for the warning, keeping focus on the checkbox
            },
          }),
          ' Mask MAC addresses (default: on)',
        ),
        redactNote,
        mode === 'live'
          ? h('p', { class: 'muted small', id: 'storage-note', text: 'The backend saves the analysis result and its report so you can reopen it from History; it does not keep the uploaded log file itself.' })
          : null,
      ),
      button('Analyse log', { kind: 'primary', id: 'analyze-btn', disabled: !canStart || busy, onClick: startAnalysis }),
    ),
  );

  for (const selector of wanted) {
    const el = container.querySelector(selector);
    if (el && !el.disabled) {
      el.focus();
      break;
    }
  }
}

/** Test hook: reset module state. */
export function _resetUploadForTests() {
  Object.assign(local, { file: null, validation: null, phase: 'idle', error: null, redact: true, origin: null });
}
