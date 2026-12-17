// Dashboard view: headline numbers and a summary of the latest analysis.
// Every number comes from the current analysis; with none loaded, nothing is shown.

import { forgetLast, lastAnalysisId, loadAnalysis, state } from './state.js';
import { appendNodes, button, clear, describeError, formatBytes, formatDateTime, h, originBadge, redactionBadge, severityBadge, stateBox, truncationNotice, unmaskedNotice, warningsBox } from './ui.js';
import { categoryLabel, truncationSummary } from './model.js';

function statCard(label, value, tone, hint) {
  return h(
    'div',
    { class: `stat-card tone-${tone}`, dataset: { stat: label } },
    h('div', { class: 'stat-value', text: String(value) }),
    h('div', { class: 'stat-label', text: label }),
    hint ? h('div', { class: 'stat-hint', text: hint }) : null,
  );
}

export function renderDashboard(container) {
  clear(container);
  appendNodes(container, h('h1', { class: 'view-title', text: 'Dashboard' }));

  if (state.loading) {
    appendNodes(container, stateBox({ kind: 'loading', title: 'Loading analysis…' }));
    return;
  }

  if (state.error) {
    const { title, text, detail } = describeError(state.error);
    const id = lastAnalysisId();
    const gone = state.error?.code === 'not_found'; // expired: retrying cannot help
    appendNodes(container, 
      stateBox({
        kind: 'error',
        title,
        text,
        detail,
        actions: [
          gone ? h('a', { class: 'btn btn-primary', href: '#/upload', text: 'Upload the log again' }) : null,
          !gone && id ? button('Retry', { kind: 'primary', onClick: () => loadAnalysis(id).catch(() => {}) }) : null,
          button('Forget last analysis', { onClick: forgetLast }),
        ].filter(Boolean),
      }),
    );
    return;
  }

  const view = state.current;
  if (!view) {
    appendNodes(container, 
      stateBox({
        kind: 'empty',
        title: 'No analysis yet',
        text: 'Upload a Bluetooth log to see error counts, detected issues and charts. Nothing is shown until a real analysis (or a clearly labelled mock one) exists.',
        actions: [h('a', { class: 'btn btn-primary', href: '#/upload', text: 'Upload a log' })],
      }),
    );
    return;
  }

  appendNodes(container, 
    h(
      'div',
      { class: 'stat-grid' },
      statCard('Entries analysed', view.total, 'neutral'),
      statCard('Errors', view.severity.ERROR, 'error'),
      statCard('Warnings', view.severity.WARNING, 'warning'),
      statCard('Info events', view.severity.INFO, 'info'),
      statCard('Detected issues', view.issueCount, 'issue', `${view.occurrenceCount} matching log lines`),
    ),
  );

  const summaryRows = [
    ['Source', view.source],
    ['Generated', formatDateTime(view.generatedAt)],
    ['Time span', view.timeSpan.first ? `${view.timeSpan.first}  →  ${view.timeSpan.last}` : '—'],
    ['MAC addresses', view.redacted === null ? 'unknown' : view.redacted ? 'masked' : 'NOT masked'],
    ['Upload', view.upload.sizeBytes === null ? '—' : formatBytes(view.upload.sizeBytes)],
    ['Analysis id', view.id ?? '—'],
  ];

  const issues = view.findings.length
    ? h(
        'ul',
        { class: 'issue-list' },
        view.findings.map((f) =>
          h(
            'li',
            {},
            severityBadge(f.severity),
            h('span', { class: 'issue-title', text: f.title }),
            h('span', { class: 'muted', text: `${f.count}× · ${categoryLabel(f.category)}` }),
          ),
        ),
      )
    : h('p', { class: 'muted', text: 'No known Bluetooth failure patterns were detected.' });

  appendNodes(container, 
    h(
      'section',
      { class: 'panel', 'aria-labelledby': 'latest-title' },
      h('div', { class: 'panel-head' }, h('h2', { id: 'latest-title', text: 'Latest analysis' }), h('span', { class: 'badges' }, originBadge(view.origin), redactionBadge(view))),
      view.origin === 'mock' ? h('p', { class: 'mock-note', text: 'MOCK DATA: a recorded sample analysis (real backend output from an earlier run), not your log.' }) : null,
      truncationNotice(view, truncationSummary(view)),
      unmaskedNotice(view),
      warningsBox(view),
      h('dl', { class: 'kv' }, summaryRows.flatMap(([k, v]) => [h('dt', { text: k }), h('dd', { text: String(v) })])),
      h('h3', { text: 'Detected issues' }),
      issues,
      h(
        'div',
        { class: 'panel-actions' },
        h('a', { class: 'btn btn-primary', href: '#/diagnostics', text: 'Open diagnostics' }),
        h('a', { class: 'btn btn-secondary', href: '#/results', text: 'Browse log entries' }),
        h('a', { class: 'btn btn-secondary', href: '#/reports', text: 'View report' }),
      ),
      h(
        'p',
        { class: 'muted small', id: 'latest-note' },
        '“Latest” is the analysis you opened last in this tab. The ',
        h('a', { href: '#/history', text: 'History page' }),
        ' lists the analyses the backend has saved (live mode) so you can reopen, download or delete them; saved results expire after the retention time shown there.',
      ),
    ),
  );
}
