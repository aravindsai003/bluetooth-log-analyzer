// Upload view: pick or drop one log file, validate it, send it to the backend,
// then load the analysis it produced.

import { analyze } from './api.js';
import { LIMITS } from './config.js';
import { getConfig } from './config.js';
import { loadAnalysis } from './state.js';
import { button, clear, describeError, formatBytes, h, originBadge, stateBox } from './ui.js';

/**
 * Client-side validation only; the backend must validate again.
 * @returns {{ok: true} | {ok: false, error: string}}
 */
export function validateFile(file, limits = LIMITS) {
  if (!file) return { ok: false, error: 'No file selected.' };
  const name = String(file.name || '');
  const dot = name.lastIndexOf('.');
  const ext = dot >= 0 ? name.slice(dot).toLowerCase() : '';
  if (!limits.extensions.includes(ext)) {
    return {
      ok: false,
      error: `Unsupported file type${ext ? ` “${ext}”` : ' (no extension)'}. Allowed: ${limits.extensions.join(', ')}.`,
    };
  }
  if (file.size === 0) return { ok: false, error: 'The file is empty.' };
  if (file.size > limits.maxBytes) {
    return { ok: false, error: `The file is ${formatBytes(file.size)}; the limit is ${formatBytes(limits.maxBytes)}.` };
  }
  return { ok: true };
}

// Module-level so the screen survives navigating away and back mid-upload.
const local = { file: null, validation: null, phase: 'idle', error: null, redact: true, analysisId: null, origin: null };
let rerender = () => {};

async function startAnalysis() {
  if (!local.file || local.phase === 'uploading') return;
  local.phase = 'uploading';
  local.error = null;
  rerender();
  try {
    const { analysisId, origin } = await analyze(local.file, { redact: local.redact });
    local.phase = 'loading';
    rerender();
    await loadAnalysis(analysisId);
    local.analysisId = analysisId;
    local.origin = origin;
    local.phase = 'done';
  } catch (error) {
    local.phase = 'error';
    local.error = error;
  }
  rerender();
}

function pick(file) {
  local.file = file;
  local.validation = validateFile(file);
  local.phase = local.validation.ok ? 'ready' : 'error';
  local.error = local.validation.ok ? null : { name: 'ValidationError', message: local.validation.error };
  rerender();
}

export function renderUpload(container) {
  rerender = () => renderUpload(container);
  clear(container);
  const busy = local.phase === 'uploading' || local.phase === 'loading';
  const { mode } = getConfig();

  const input = h('input', {
    type: 'file',
    id: 'file-input',
    class: 'visually-hidden',
    accept: LIMITS.extensions.join(','),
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
    h('span', { class: 'muted', text: `Allowed: ${LIMITS.extensions.join(', ')} · max ${formatBytes(LIMITS.maxBytes)}` }),
  );

  container.append(
    h('h1', { class: 'view-title', text: 'Upload log' }),
    mode === 'mock'
      ? h('p', { class: 'mock-note', text: 'Mock mode: the file is NOT sent anywhere and its contents are ignored. A bundled sample analysis is returned instead: a file name containing “json” gives the full sample, one containing “dmesg” gives the dmesg sample, anything else gives a sample in today’s partial backend shape. Switch to live mode in Settings to analyse the file with the backend.' })
      : null,
    h('section', { class: 'panel' }, input, zone),
  );

  const panel = container.querySelector('.panel');

  if (local.file) {
    panel.append(
      h(
        'div',
        { class: 'file-info', id: 'file-info' },
        h('span', { class: 'file-name', text: local.file.name }),
        h('span', { class: 'muted', text: formatBytes(local.file.size) }),
      ),
    );
  }

  if (local.phase === 'error' && local.error) {
    const { title, text, detail } = describeError(local.error);
    panel.append(
      stateBox({
        kind: 'error',
        title: local.error.name === 'ValidationError' ? 'Cannot analyse this file' : title,
        text,
        detail,
        actions: local.validation?.ok ? [button('Try again', { kind: 'primary', onClick: startAnalysis })] : [],
      }),
    );
  }

  if (busy) {
    panel.append(
      stateBox({
        kind: 'loading',
        title: local.phase === 'uploading' ? (mode === 'mock' ? 'Preparing mock analysis…' : 'Uploading and analysing…') : 'Loading results…',
        text: 'Large logs can take a while. Keep this tab open.',
      }),
    );
  }

  if (local.phase === 'done') {
    panel.append(
      h(
        'div',
        { class: 'state-box state-success', role: 'status', id: 'upload-success' },
        h('h3', { text: 'Analysis complete' }),
        originBadge(local.origin),
        h(
          'div',
          { class: 'state-actions' },
          h('a', { class: 'btn btn-primary', href: '#/dashboard', text: 'Open dashboard' }),
          h('a', { class: 'btn btn-secondary', href: '#/diagnostics', text: 'View diagnostics' }),
          h('a', { class: 'btn btn-secondary', href: '#/results', text: 'Browse entries' }),
        ),
      ),
    );
  }

  const canStart = local.phase === 'ready' || (local.phase === 'error' && local.validation?.ok);
  panel.append(
    h(
      'div',
      { class: 'upload-actions' },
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
          },
        }),
        ' Mask MAC addresses in results (recommended)',
      ),
      button('Analyse log', { kind: 'primary', id: 'analyze-btn', disabled: !canStart || busy, onClick: startAnalysis }),
    ),
  );
}

/** Test hook: reset module state. */
export function _resetUploadForTests() {
  Object.assign(local, { file: null, validation: null, phase: 'idle', error: null, redact: true, analysisId: null, origin: null });
}
