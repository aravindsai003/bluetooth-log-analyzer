// Reports view: summary, findings, the backend's report text, and downloads.

import { getReport } from './api.js';
import { categoryLabel } from './model.js';
import { state } from './state.js';
import { button, clear, describeError, downloadText, formatDateTime, h, originBadge, safeFilePart, severityBadge, stateBox } from './ui.js';

// Report text cache for the current analysis only (id + origin).
let cache = { key: null, text: null };

export function renderReports(container) {
  clear(container);
  container.append(h('h1', { class: 'view-title', text: 'Reports' }));

  if (state.loading) {
    container.append(stateBox({ kind: 'loading', title: 'Loading analysis…' }));
    return;
  }
  if (state.error) {
    const { title, text, detail } = describeError(state.error);
    container.append(stateBox({ kind: 'error', title, text, detail }));
    return;
  }
  const view = state.current;
  if (!view) {
    container.append(
      stateBox({
        kind: 'empty',
        title: 'No analysis loaded',
        text: 'Run an analysis to view or download its report.',
        actions: [h('a', { class: 'btn btn-primary', href: '#/upload', text: 'Upload a log' })],
      }),
    );
    return;
  }

  const suffix = view.origin === 'mock' ? '-MOCK' : '';
  const baseName = `bluetooth-report-${safeFilePart(view.id)}${suffix}`;

  container.append(
    h('div', { class: 'view-sub' }, h('span', { class: 'muted', text: view.source }), originBadge(view.origin)),
    h(
      'section',
      { class: 'panel', id: 'report-summary' },
      h('h2', { text: 'Summary' }),
      h(
        'dl',
        { class: 'kv' },
        ...[
          ['Source', view.source],
          ['Generated', formatDateTime(view.generatedAt)],
          ['Entries', String(view.total)],
          ['Errors / warnings / info', `${view.severity.ERROR} / ${view.severity.WARNING} / ${view.severity.INFO}`],
          ['Detected issues', `${view.issueCount} (${view.occurrenceCount} matching lines)`],
        ].flatMap(([k, v]) => [h('dt', { text: k }), h('dd', { text: v })]),
      ),
      h('h3', { text: 'Findings' }),
      view.findings.length
        ? h(
            'ol',
            { class: 'report-findings' },
            view.findings.map((f) =>
              h(
                'li',
                {},
                h('div', {}, severityBadge(f.severity), ' ', h('strong', { text: f.title }), h('span', { class: 'muted', text: ` · ${categoryLabel(f.category)} · ${f.count}×` })),
                f.advice ? h('p', { text: f.advice }) : null,
              ),
            ),
          )
        : h('p', { class: 'muted', text: 'No known failure patterns detected.' }),
      view.topProblems.length ? h('h3', { text: 'Most repeated problems' }) : null,
      view.topProblems.length
        ? h('ul', {}, view.topProblems.map((p) => h('li', {}, severityBadge(p.severity), ` ${p.count}× `, h('code', { text: p.message }))))
        : null,
    ),
  );

  const reportHost = h('section', { class: 'panel', id: 'report-text' });
  container.append(reportHost);
  loadReportText(reportHost, view, baseName);
}

function jsonDownload(view, baseName) {
  return button('Download results (JSON)', {
    id: 'download-json',
    onClick: () => downloadText(`${baseName}.json`, `${JSON.stringify(view.raw, null, 2)}\n`, 'application/json'),
  });
}

async function loadReportText(host, view, baseName) {
  const key = `${view.origin}:${view.id}`;
  const head = h('div', { class: 'panel-head' }, h('h2', { text: 'Backend report' }), originBadge(view.origin));

  const draw = (text) => {
    clear(host);
    host.append(
      head,
      h(
        'div',
        { class: 'panel-actions' },
        button('Download report (.md)', { kind: 'primary', id: 'download-report', onClick: () => downloadText(`${baseName}.md`, text, 'text/markdown') }),
        jsonDownload(view, baseName),
      ),
      h('pre', { class: 'report-pre', id: 'report-pre', tabindex: '0', text }),
    );
  };

  if (cache.key === key && cache.text) {
    draw(cache.text);
    return;
  }

  clear(host);
  host.append(head, stateBox({ kind: 'loading', title: 'Fetching report…' }));
  try {
    const { text } = await getReport(view.id);
    cache = { key, text };
    // The user may have navigated away or loaded another analysis meanwhile.
    if (host.isConnected && state.current === view) draw(text);
  } catch (error) {
    if (!(host.isConnected && state.current === view)) return;
    const { title, text, detail } = describeError(error);
    clear(host);
    host.append(
      head,
      stateBox({
        kind: 'error',
        title,
        text,
        detail,
        actions: [button('Retry', { kind: 'primary', onClick: () => loadReportText(host, view, baseName) }), jsonDownload(view, baseName)],
      }),
    );
  }
}
