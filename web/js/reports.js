// Reports view: summary, findings, the backend's report text, and downloads.

import { getReport } from './api.js';
import { categoryLabel } from './model.js';
import { state } from './state.js';
import { appendNodes, button, clear, describeError, downloadText, formatDateTime, h, originBadge, redactionBadge, severityBadge, stateBox, truncationNotice, unmaskedNotice, warningsBox } from './ui.js';
import { truncationSummary } from './model.js';

// Report text cache for the current analysis only (id + origin).
let cache = { key: null, report: null };

// Forget the cached report when the signed-in person changes (defence in depth: the key is
// analysis id + origin, so another person could not reach it, but nothing should outlive a session).
export function resetReports() { cache = { key: null, report: null }; }

export const MOCK_BANNER = '> MOCK DATA: recorded sample analysis (real backend output from an earlier run), not your log.\n\n';

/** Filename for a download. Live: exactly what the backend named it. Mock: marked so it cannot be mistaken for a real report. */
export function downloadName(view, backendName, fallback, ext) {
  const name = backendName || fallback;
  if (view.origin !== 'mock') return name;
  return name.replace(/(\.[^.]+)?$/, (m) => `-MOCK${m || ext}`);
}

export function renderReports(container) {
  clear(container);
  appendNodes(container, h('h1', { class: 'view-title', text: 'Reports' }));

  if (state.loading) {
    appendNodes(container, stateBox({ kind: 'loading', title: 'Loading analysis…' }));
    return;
  }
  if (state.error) {
    const { title, text, detail } = describeError(state.error);
    appendNodes(container, stateBox({ kind: 'error', title, text, detail }));
    return;
  }
  const view = state.current;
  if (!view) {
    appendNodes(container, 
      stateBox({
        kind: 'empty',
        title: 'No analysis loaded',
        text: 'Run an analysis to view or download its report.',
        actions: [h('a', { class: 'btn btn-primary', href: '#/upload', text: 'Upload a log' })],
      }),
    );
    return;
  }

  appendNodes(container, 
    h('div', { class: 'view-sub' }, h('span', { class: 'muted', text: view.source }), originBadge(view.origin), redactionBadge(view)),
    truncationNotice(view, truncationSummary(view)),
    unmaskedNotice(view),
    warningsBox(view),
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
  appendNodes(container, reportHost);
  loadReportText(reportHost, view);
}

function jsonDownload(view) {
  return button('Download results (JSON)', {
    id: 'download-json',
    onClick: () => downloadText(downloadName(view, null, `bluetooth-results-${(view.id || 'analysis').slice(0, 8)}.json`, '.json'), `${JSON.stringify(view.raw, null, 2)}\n`, 'application/json'),
  });
}

async function loadReportText(host, view) {
  const key = `${view.origin}:${view.id}`;
  const head = h('div', { class: 'panel-head' }, h('h2', { text: 'Backend report' }), originBadge(view.origin));

  if (!view.report.available) {
    clear(host);
    host.append(head, stateBox({ kind: 'empty', title: 'No report available', text: 'The backend says no report can be downloaded for this analysis.', actions: [jsonDownload(view)] }));
    return;
  }

  const draw = ({ text, filename }) => {
    clear(host);
    const saveAs = downloadName(view, filename, `bluetooth-report-${(view.id || 'analysis').slice(0, 8)}.md`, '.md');
    host.append(
      head,
      h(
        'div',
        { class: 'panel-actions' },
        button('Download report (.md)', {
          kind: 'primary',
          id: 'download-report',
          onClick: () => downloadText(saveAs, view.origin === 'mock' ? MOCK_BANNER + text : text, 'text/markdown'),
        }),
        h('span', { class: 'muted small', id: 'report-filename', text: saveAs }),
        jsonDownload(view),
      ),
      h('pre', { class: 'report-pre', id: 'report-pre', tabindex: '0', text }),
    );
  };

  if (cache.key === key && cache.report) {
    draw(cache.report);
    return;
  }

  clear(host);
  host.append(head, stateBox({ kind: 'loading', title: 'Fetching report…' }));
  try {
    const report = await getReport(view.id, { reportUrl: view.report.url, fallbackFilename: view.report.filename });
    cache = { key, report };
    // The user may have navigated away or loaded another analysis meanwhile.
    if (host.isConnected && state.current === view) draw(report);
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
        actions: [
          error.code === 'not_found' ? h('a', { class: 'btn btn-primary', href: '#/upload', text: 'Upload the log again' }) : button('Retry', { kind: 'primary', id: 'report-retry', onClick: () => loadReportText(host, view).then(() => host.querySelector('#download-report, #report-retry')?.focus()) }),
          jsonDownload(view),
        ],
      }),
    );
  }
}
