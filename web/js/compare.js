// Compare tab: upload an older build's log (baseline, N-1) and a newer one (candidate, N),
// analyse both, ask GET /api/compare, and show what is new, fixed, still present, worse or better.
// Everything on screen is built with textContent (h()), never innerHTML: log lines, file names and
// labels are untrusted. Class names (.cmp-*) are the contract with ATLAS, who owns the CSS.

import { analyze, compareBuilds, getCompareReport } from './api.js';
import { getConfig } from './config.js';
import { countWithRate, DEFAULT_LABELS, exampleProblems, formatDelta, MAX_LABEL_LENGTH, problemBadge, SLOT_TITLES, slotProblem, unmatchedText } from './compare-model.js';
import { categoryLabel } from './model.js';
import { downloadName, MOCK_BANNER } from './reports.js';
import { displayName } from './safe.js';
import { sessionGeneration } from './session.js';
import { maxUploadBytes } from './state.js';
import { validateFile } from './upload.js';
import { appendNodes, button, clear, describeError, downloadText, formatBytes, h, originBadge, severityBadge, stateBox } from './ui.js';

const SLOTS = ['baseline', 'candidate'];
const freshSlot = () => ({ file: null, validation: null, analysisId: null });
const freshLocal = () => ({
  baseline: freshSlot(),
  candidate: freshSlot(),
  labels: { baseline: '', candidate: '' },
  redact: true,
  phase: 'idle', // idle | running | done | error
  steps: { baseline: 'waiting', candidate: 'waiting', compare: 'waiting' }, // waiting | working | done | failed
  error: null,
  errorStep: null, // 'baseline' | 'candidate' | 'compare'
  errorSlot: null, // the slot a 400/404 from the comparison names
  slotNotice: null, // { slot, title, text }
  view: null,
  origin: null,
  sentLabels: { baseline: null, candidate: null },
  report: { phase: 'idle', error: null },
});
let local = freshLocal();
let rerender = () => {};
let focusAfter = null;

/** Forget the chosen files, the uploaded ids and any result (called when someone signs in or out). */
export function resetCompare() {
  local = freshLocal();
}

function pick(which, file) {
  const slot = local[which];
  slot.file = file;
  slot.validation = validateFile(file, { maxBytes: maxUploadBytes() });
  slot.analysisId = null; // a different file means the earlier upload no longer applies
  local.view = null;
  local.slotNotice = null;
  local.report = { phase: 'idle', error: null };
  local.phase = slot.validation.ok ? 'idle' : 'error';
  local.error = slot.validation.ok ? null : { name: 'ValidationError', message: `${which === 'baseline' ? 'Baseline' : 'Candidate'}: ${slot.validation.error}` };
  local.errorStep = null;
  local.errorSlot = slot.validation.ok ? null : which;
  rerender();
}

/** Both files present and acceptable. Returns an error message or null. */
function missingInput() {
  for (const which of SLOTS) {
    const slot = local[which];
    if (!slot.file) return `Choose the ${which} log first.`;
    if (!slot.validation?.ok) return `${which === 'baseline' ? 'Baseline' : 'Candidate'}: ${slot.validation?.error || 'this file cannot be used.'}`;
  }
  return null;
}

async function run() {
  if (local.phase === 'running') return;
  const missing = missingInput();
  if (missing) {
    local.phase = 'error';
    local.error = { name: 'ValidationError', message: missing };
    local.errorStep = null;
    rerender();
    return;
  }
  const generation = sessionGeneration();
  local.phase = 'running';
  local.error = null;
  local.errorStep = null;
  local.errorSlot = null;
  local.slotNotice = null;
  local.view = null;
  local.report = { phase: 'idle', error: null };
  local.steps = { baseline: 'waiting', candidate: 'waiting', compare: 'waiting' };
  rerender();

  let step = 'baseline';
  try {
    // One upload at a time, to stay inside the server's upload limits. An upload that already worked is kept,
    // so after a failure only the part that failed is repeated.
    for (const which of SLOTS) {
      step = which;
      const slot = local[which];
      if (slot.analysisId) {
        local.steps[which] = 'done';
        continue;
      }
      local.steps[which] = 'working';
      rerender();
      const result = await analyze(slot.file, { redact: local.redact });
      if (generation !== sessionGeneration()) return; // someone else is signed in now: this answer is not theirs
      slot.analysisId = result.raw.analysis_id;
      local.steps[which] = 'done';
    }
    step = 'compare';
    local.steps.compare = 'working';
    rerender();
    const sent = { baseline: local.labels.baseline, candidate: local.labels.candidate };
    const { origin, view } = await compareBuilds({
      baseline: local.baseline.analysisId,
      candidate: local.candidate.analysisId,
      baselineLabel: sent.baseline,
      candidateLabel: sent.candidate,
    });
    if (generation !== sessionGeneration()) return;
    local.steps.compare = 'done';
    local.view = view;
    local.origin = origin;
    local.sentLabels = sent;
    local.phase = 'done';
    focusAfter = ['#cmp-verdict'];
  } catch (error) {
    if (generation !== sessionGeneration()) return;
    local.steps[step] = 'failed';
    local.phase = 'error';
    local.error = error;
    local.errorStep = step;
    const about = step === 'compare' ? slotProblem(error) : null;
    if (about) {
      local.errorSlot = about.slot;
      local.slotNotice = about;
      if (about.clear) local[about.slot].analysisId = null; // so the next try uploads that log again
    } else if (step !== 'compare') {
      local.errorSlot = step;
    }
    focusAfter = ['#cmp-error', '#cmp-run'];
  }
  rerender();
}

async function downloadReport() {
  const view = local.view;
  if (!view || local.report.phase === 'working') return;
  const generation = sessionGeneration();
  local.report = { phase: 'working', error: null };
  rerender();
  try {
    const { text, filename } = await getCompareReport(view, { labels: local.sentLabels });
    if (generation !== sessionGeneration()) return;
    const saveAs = downloadName({ origin: local.origin }, filename, 'bluetooth-compare.md', '.md');
    downloadText(saveAs, local.origin === 'mock' ? MOCK_BANNER + text : text, 'text/markdown');
    local.report = { phase: 'done', error: null };
  } catch (error) {
    if (generation !== sessionGeneration()) return;
    local.report = { phase: 'error', error };
  }
  focusAfter = ['#cmp-download'];
  rerender();
}

// ---- Rendering -----------------------------------------------------------------------------------------------

function slotCard(which, busy) {
  const slot = local[which];
  const id = `cmp-${which}`;
  const input = h('input', {
    type: 'file',
    id: `${id}-file`,
    class: 'visually-hidden',
    disabled: busy,
    onChange: (event) => {
      const [file] = event.target.files;
      if (file) pick(which, file);
    },
  });
  const zone = h(
    'label',
    {
      class: `dropzone${busy ? ' is-busy' : ''}`,
      for: `${id}-file`,
      id: `${id}-zone`,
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
          local.phase = 'error';
          local.error = { name: 'ValidationError', message: `Please drop exactly one ${which} log file.` };
          local.errorStep = null;
          local.errorSlot = which;
          rerender();
          return;
        }
        pick(which, files[0]);
      },
    },
    h('strong', { text: slot.file ? 'Choose a different file' : 'Drag a log file here, or click to browse' }),
    h('span', { class: 'muted', text: `Plain-text UTF-8 logs, up to ${formatBytes(maxUploadBytes())}` }),
  );
  const labelInput = h('input', {
    type: 'text',
    id: `${id}-label`,
    class: 'input',
    maxlength: MAX_LABEL_LENGTH,
    placeholder: DEFAULT_LABELS[which],
    autocomplete: 'off',
    value: local.labels[which],
    disabled: busy,
    onInput: (event) => {
      local.labels[which] = event.target.value;
    },
  });
  return h(
    'section',
    { class: `panel cmp-slot cmp-slot--${which}`, id: `${id}-slot`, 'aria-labelledby': `${id}-title` },
    h('h2', { id: `${id}-title`, text: SLOT_TITLES[which] }),
    input,
    zone,
    slot.file
      ? h(
          'div',
          { class: 'file-info', id: `${id}-info` },
          h('span', { class: 'file-name', title: displayName(slot.file.name), text: displayName(slot.file.name) }),
          h('span', { class: 'muted', text: formatBytes(slot.file.size) }),
          slot.analysisId ? h('span', { class: 'badge', id: `${id}-uploaded`, text: 'Uploaded' }) : null,
        )
      : null,
    slot.validation?.ok && slot.validation.hint ? h('p', { class: 'muted small', id: `${id}-hint`, text: slot.validation.hint }) : null,
    h('div', { class: 'field' }, h('label', { for: `${id}-label`, text: 'Label (optional)' }), labelInput, h('p', { class: 'muted small', text: `Shown in the result. Up to ${MAX_LABEL_LENGTH} characters; MAC addresses are masked.` })),
  );
}

const STEP_TEXT = {
  baseline: { working: 'Uploading and analysing the baseline log…', done: 'Baseline log analysed.', failed: 'The baseline upload failed.', waiting: 'Baseline log: waiting.' },
  candidate: { working: 'Uploading and analysing the candidate log…', done: 'Candidate log analysed.', failed: 'The candidate upload failed.', waiting: 'Candidate log: waiting.' },
  compare: { working: 'Comparing the two builds…', done: 'Comparison ready.', failed: 'The comparison failed.', waiting: 'Comparison: waiting.' },
};

function progress() {
  return h(
    'ol',
    { class: 'cmp-progress', id: 'cmp-progress', role: 'status', 'aria-label': 'Progress' },
    ['baseline', 'candidate', 'compare'].map((key) => h('li', { dataset: { step: key, state: local.steps[key] }, text: STEP_TEXT[key][local.steps[key]] })),
  );
}

function errorBox() {
  if (!local.error) return null;
  if (local.error.name === 'ValidationError') {
    return h('div', { id: 'cmp-error' }, stateBox({ kind: 'error', title: 'Cannot compare yet', text: local.error.message }));
  }
  const { title, text, detail } = describeError(local.error);
  const notice = local.slotNotice;
  const step = local.errorStep;
  const heading = notice ? notice.title : step === 'baseline' || step === 'candidate' ? `The ${step} upload failed` : title;
  const body = notice ? notice.text : step === 'baseline' || step === 'candidate' ? `${text}${title && title !== text ? ` (${title})` : ''}` : text;
  const keepNote = step === 'candidate' && local.baseline.analysisId ? 'The baseline log was already analysed and is kept, so only the candidate is sent again.' : null;
  return h(
    'div',
    { id: 'cmp-error', tabindex: '-1' },
    stateBox({
      kind: 'error',
      title: heading,
      text: body,
      detail: [keepNote, detail].filter(Boolean).join(' ') || undefined,
      actions: [button('Try again', { kind: 'primary', id: 'cmp-retry', onClick: run })],
    }),
  );
}

function sideCell(side) {
  return h('td', { text: countWithRate(side) });
}

function resultView(view, origin) {
  const pass = view.verdict.status === 'pass';
  const names = `${displayName(view.baseline.label, { max: 80 })} → ${displayName(view.candidate.label, { max: 80 })}`;
  const verdict = h(
    'section',
    { class: `panel cmp-verdict cmp-verdict--${pass ? 'pass' : 'fail'}`, id: 'cmp-verdict', tabindex: '-1', role: 'status', dataset: { verdict: view.verdict.status } },
    h('h2', { text: `Verdict: ${pass ? 'Pass' : 'Fail'}${view.verdict.outcome ? ` (${view.verdict.outcome})` : ''}` }),
    h('p', { class: 'muted', id: 'cmp-names', text: names }),
    h('p', { class: 'muted', id: 'cmp-kernels', text: `Kernel: ${view.baseline.kernelVersion ?? 'not found in the log'} → ${view.candidate.kernelVersion ?? 'not found in the log'}` }),
    originBadge(origin),
    view.verdict.reasons.length ? h('ul', { id: 'cmp-reasons' }, view.verdict.reasons.map((reason) => h('li', { text: reason }))) : h('p', { id: 'cmp-reasons', text: pass ? 'No new problems and nothing got worse.' : 'No reasons were given.' }),
  );

  // One row per count: what it is, how many, and what it means. Labels are fixed text; counts are numbers.
  const stat = (key, cls, label, value, meaning) =>
    h(
      'tr',
      { class: `cmp-stat cmp-stat--${cls}`, dataset: { stat: key } },
      h('th', { scope: 'row', text: label }),
      h('td', { class: 'cmp-stat-value', text: String(value) }),
      h('td', { class: 'muted', text: meaning }),
    );
  const group = (title, ...rows) => h('tbody', {}, h('tr', { class: 'cmp-stat-group' }, h('th', { scope: 'colgroup', colspan: '3', text: title })), ...rows);
  const summary = h(
    'section',
    { class: 'panel', id: 'cmp-summary-panel', 'aria-labelledby': 'cmp-summary-title' },
    h('h2', { id: 'cmp-summary-title', text: 'Summary' }),
    h(
      'table',
      { class: 'table cmp-table cmp-summary', id: 'cmp-summary' },
      h('caption', { class: 'visually-hidden', text: 'How many problems are new, fixed, still present, worse, better or the same' }),
      h('thead', {}, h('tr', {}, ['Result', 'Problems', 'What it means'].map((c) => h('th', { scope: 'col', text: c })))),
      group(
        'Problems in either build',
        stat('new', 'new', 'New', view.summary.new, 'Only in the newer build'),
        stat('fixed', 'fixed', 'Fixed', view.summary.fixed, 'Only in the older build'),
        stat('still_present', 'still', 'Still present', view.summary.still_present, 'In both builds'),
      ),
      group(
        'Problems in both builds',
        stat('worse', 'worse', 'Worse', view.summary.worse, 'Happens more often in the newer build'),
        stat('better', 'better', 'Better', view.summary.better, 'Happens less often in the newer build'),
        stat('same', 'same', 'Same', view.summary.same, 'Happens as often as before'),
      ),
    ),
  );

  const problems = h(
    'section',
    { class: 'panel', id: 'cmp-problems-panel', 'aria-labelledby': 'cmp-problems-title' },
    h('h2', { id: 'cmp-problems-title', text: 'Known problems' }),
    view.problems.length === 0
      ? h('p', { class: 'cmp-empty', id: 'cmp-no-problems', text: 'No known problems were found in either build.' })
      : h(
          'div',
          { class: 'table-wrap', tabindex: '0', role: 'region', 'aria-label': 'Known problems (scrolls sideways on narrow screens)' },
          h(
            'table',
            { class: 'table cmp-table', id: 'cmp-problems' },
            h('caption', { class: 'visually-hidden', text: 'Problems found in the two builds, regressions first' }),
            h('thead', {}, h('tr', {}, ['Problem', 'Severity', 'Change', displayName(view.baseline.label, { max: 40 }), displayName(view.candidate.label, { max: 40 }), 'Difference'].map((c) => h('th', { scope: 'col', text: c })))),
            h(
              'tbody',
              {},
              view.problems.map((p) => {
                const badge = problemBadge(p);
                return h(
                  'tr',
                  { dataset: { rule: p.rule, status: p.status, trend: p.trend ?? '' } },
                  h('th', { scope: 'row' }, h('span', { text: p.title }), h('br'), h('span', { class: 'muted small', text: p.advice })),
                  h('td', {}, severityBadge(p.severity)),
                  h('td', {}, h('span', { class: `cmp-badge cmp-badge--${badge.key}`, text: badge.label })),
                  sideCell(p.baseline),
                  sideCell(p.candidate),
                  h('td', { text: formatDelta(p.delta) }),
                );
              }),
            ),
          ),
        ),
  );

  const examples = exampleProblems(view);
  const exampleBox = examples.length
    ? h(
        'section',
        { class: 'panel', id: 'cmp-examples', 'aria-labelledby': 'cmp-examples-title' },
        h('h2', { id: 'cmp-examples-title', text: 'Example log lines' }),
        h('p', { class: 'muted small', text: 'From the candidate build, for problems that are new or got worse. Log text is shown as plain text.' }),
        examples.map((p) =>
          h(
            'div',
            { class: 'cmp-example', dataset: { rule: p.rule } },
            h('h3', { text: p.title }),
            [['First seen', p.candidate.firstSeen], ['Last seen', p.candidate.lastSeen]].filter(([, s]) => s).map(([label, s]) =>
              h('p', {}, h('strong', { text: `${label}: ` }), h('span', { class: 'muted', text: s.timestamp ? `${s.timestamp} ` : '' }), h('code', { text: `${s.source ? `${s.source}: ` : ''}${s.message}` })),
            ),
          ),
        ),
      )
    : null;

  const areas = h(
    'section',
    { class: 'panel', id: 'cmp-areas-panel', 'aria-labelledby': 'cmp-areas-title' },
    h('h2', { id: 'cmp-areas-title', text: 'Areas' }),
    view.categories.length
      ? h('ul', { class: 'cmp-areas', id: 'cmp-areas' }, view.categories.map((c) => h('li', { dataset: { category: c.category, outcome: c.outcome } }, h('strong', { text: categoryLabel(c.category) }), ` — ${c.outcome || 'no outcome given'}: ${c.new} new, ${c.fixed} fixed, ${c.stillPresent} still present (${c.baselineCount ?? '—'} → ${c.candidateCount ?? '—'} lines)`)))
      : h('p', { class: 'cmp-empty', id: 'cmp-areas', text: 'No areas to report.' }),
  );

  const severity = view.severity.length
    ? h(
        'section',
        { class: 'panel', id: 'cmp-severity-panel', 'aria-labelledby': 'cmp-severity-title' },
        h('h2', { id: 'cmp-severity-title', text: 'Lines by severity' }),
        h(
          'div',
          { class: 'table-wrap', tabindex: '0', role: 'region', 'aria-label': 'Lines by severity (scrolls sideways on narrow screens)' },
          h(
            'table',
            { class: 'table cmp-table', id: 'cmp-severity' },
            h('caption', { class: 'visually-hidden', text: 'Log lines by severity in each build' }),
            h('thead', {}, h('tr', {}, ['Severity', displayName(view.baseline.label, { max: 40 }), displayName(view.candidate.label, { max: 40 }), 'Difference'].map((c) => h('th', { scope: 'col', text: c })))),
            h('tbody', {}, view.severity.map((r) => h('tr', { dataset: { level: r.level } }, h('th', { scope: 'row' }, severityBadge(r.level)), h('td', { text: String(r.baseline ?? '—') }), h('td', { text: String(r.candidate ?? '—') }), h('td', { text: formatDelta(r.delta) })))),
          ),
        ),
      )
    : null;

  const sizes = view.logSize
    ? `Log size: ${view.logSize.baselineEntries ?? '—'} entries in the baseline, ${view.logSize.candidateEntries ?? '—'} in the candidate${view.logSize.ratio !== null ? ` (ratio ${view.logSize.ratio})` : ''}. ${view.logSize.comparable === false ? 'The sizes differ a lot, so compare the per-1,000 rates.' : ''}`.trim()
    : null;
  const unmatchedLine = view.unmatched
    ? `Error lines no rule matches: ${unmatchedText(view.unmatched.baseline)} in the baseline, ${unmatchedText(view.unmatched.candidate)} in the candidate.`
    : 'Error lines no rule matches: unknown.';
  const notes = h(
    'section',
    { class: 'panel cmp-notes', id: 'cmp-notes', 'aria-labelledby': 'cmp-notes-title' },
    h('h2', { id: 'cmp-notes-title', text: 'Notes' }),
    h('p', { id: 'cmp-unmatched', text: unmatchedLine }),
    sizes ? h('p', { id: 'cmp-logsize', text: sizes }) : null,
    view.warnings.length ? h('ul', { id: 'cmp-warnings' }, view.warnings.map((w) => h('li', { dataset: { code: w.code }, text: w.message }))) : h('p', { class: 'muted', id: 'cmp-warnings', text: 'The backend raised no warnings about these two logs.' }),
  );

  const saveName = downloadName({ origin }, view.report.filename, 'bluetooth-compare.md', '.md');
  const report = h(
    'section',
    { class: 'panel', id: 'cmp-report', 'aria-labelledby': 'cmp-report-title' },
    h('h2', { id: 'cmp-report-title', text: 'Report' }),
    view.report.available
      ? h('div', { class: 'panel-actions' }, button(local.report.phase === 'working' ? 'Preparing report…' : 'Download report (.md)', { kind: 'primary', id: 'cmp-download', disabled: local.report.phase === 'working', onClick: downloadReport }), h('span', { class: 'muted small', id: 'cmp-report-filename', text: saveName }))
      : h('p', { class: 'muted', id: 'cmp-download-none', text: 'The backend says no report can be downloaded for this comparison.' }),
    local.report.phase === 'error' ? stateBox({ kind: 'error', ...describeError(local.report.error), actions: [] }) : null,
  );

  return [verdict, summary, problems, exampleBox, areas, severity, notes, report];
}

export function renderCompare(container) {
  rerender = () => {
    if (container.dataset.route === 'compare') renderCompare(container);
  };
  const hadFocus = document.activeElement && container.contains(document.activeElement) ? document.activeElement.id : '';
  const wanted = focusAfter ?? (hadFocus ? [`#${hadFocus}`] : []);
  focusAfter = null;
  clear(container);
  const busy = local.phase === 'running';
  const { mode } = getConfig();

  const redactNote = local.redact
    ? h('p', { class: 'muted small', id: 'cmp-redact-help', text: 'MAC addresses are shown as <MAC> in both analyses and the report. The same setting is used for both logs.' })
    : h('p', { class: 'notice notice-privacy', id: 'cmp-redact-warning', role: 'alert' }, h('strong', { text: 'Masking is off. ' }), 'Both analyses and the report will contain real MAC addresses, and the backend will save them that way until you delete them (History). Do not share them.');

  appendNodes(
    container,
    h('h1', { class: 'view-title', text: 'Compare builds' }),
    h('p', { class: 'muted', text: 'Upload the log of an older build and of a newer build to see which known problems are new, fixed, still present, worse or better.' }),
    mode === 'mock' ? h('p', { class: 'mock-note', id: 'cmp-mock-note', text: 'Mock mode: nothing is sent anywhere and the file contents are ignored. A recorded example comparison (real backend output for two sample logs) is shown. Switch to live mode in Settings to compare your own logs.' }) : null,
    h('div', { class: 'cmp', id: 'compare-view' }, h('div', { class: 'cmp-slots' }, slotCard('baseline', busy), slotCard('candidate', busy))),
  );
  const view = container.querySelector('#compare-view');
  view.append(
    h(
      'div',
      { class: 'upload-actions' },
      h(
        'div',
        {},
        h('label', { class: 'check' }, h('input', {
          type: 'checkbox',
          id: 'cmp-redact',
          checked: local.redact,
          disabled: busy,
          onChange: (event) => {
            local.redact = event.target.checked;
            // The two logs must be analysed with the same masking, so earlier uploads are sent again.
            local.baseline.analysisId = null;
            local.candidate.analysisId = null;
            local.view = null;
            rerender();
          },
        }), ' Mask MAC addresses (default: on)'),
        redactNote,
        mode === 'live' ? h('p', { class: 'muted small', id: 'cmp-storage-note', text: 'Both logs are saved as normal analyses (see History) so the comparison can read them. Delete them there when you are done.' }) : null,
      ),
      button(busy ? 'Comparing…' : 'Compare builds', { kind: 'primary', id: 'cmp-run', disabled: busy, onClick: run }),
    ),
  );
  if (busy || (local.phase === 'error' && local.errorStep)) view.append(progress());
  if (local.phase === 'error') appendNodes(view, errorBox());
  if (local.phase === 'done' && local.view) appendNodes(view, resultView(local.view, local.origin));

  for (const selector of wanted) {
    const el = container.querySelector(selector);
    if (el && !el.disabled) {
      el.focus();
      break;
    }
  }
}
