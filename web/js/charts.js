// Charts view (Chart.js, vendored in web/vendor/chart.umd.js).
// All data comes from the current analysis; where the returned data cannot
// support a chart, the card says so instead of drawing something misleading.

import { buildTimeline, categoryDistribution, problemsBySource, truncationSummary } from './model.js';
import { state } from './state.js';
import { appendNodes, clear, describeError, h, originBadge, stateBox, truncationNotice } from './ui.js';

export const SEVERITY_COLORS = { ERROR: '#ef6b6b', WARNING: '#f2b84b', INFO: '#6aa9f4' };
const CATEGORY_COLORS = ['#6aa9f4', '#b48ef5', '#4fd1b0', '#f2b84b', '#ef6b6b', '#8fd14f', '#f58ec5', '#9aa4b2'];

let instances = [];

export function destroyCharts() {
  for (const chart of instances) chart.destroy();
  instances = [];
}

function entriesNote(view) {
  return view.entriesTruncated
    ? `Built from the ${view.entries.length.toLocaleString('en-US')} of ${view.entriesTotal.toLocaleString('en-US')} entries returned.`
    : '';
}

function chartCard(title, note) {
  const canvas = h('canvas', { role: 'img' });
  const body = h('div', { class: 'chart-body' }, canvas);
  const card = h(
    'section',
    { class: 'panel chart-card', dataset: { chart: title } },
    h('h2', { text: title }),
    note ? h('p', { class: 'muted small', text: note }) : null,
    body,
  );
  return { card, canvas, body };
}

function unsupported(title, reason) {
  return h(
    'section',
    { class: 'panel chart-card', dataset: { chart: title, unsupported: 'true' } },
    h('h2', { text: title }),
    stateBox({ kind: 'empty', title: 'Not available for this analysis', text: reason }),
  );
}

function draw(canvas, config, label) {
  canvas.setAttribute('aria-label', label);
  const chart = new Chart(canvas, config);
  instances.push(chart);
  canvas.dataset.chartReady = 'true';
  return chart;
}

function applyTheme() {
  const css = getComputedStyle(document.documentElement);
  Chart.defaults.color = css.getPropertyValue('--text-dim').trim() || '#9aa4b2';
  Chart.defaults.borderColor = css.getPropertyValue('--border').trim() || '#2a3140';
  Chart.defaults.font.family = css.getPropertyValue('--font-ui').trim() || 'system-ui, sans-serif';
  // Dataset colours come from the theme tokens too (the hex values above are only the fallback).
  const token = (name, fallback) => css.getPropertyValue(name).trim() || fallback;
  SEVERITY_COLORS.ERROR = token('--error', SEVERITY_COLORS.ERROR);
  SEVERITY_COLORS.WARNING = token('--warning', SEVERITY_COLORS.WARNING);
  SEVERITY_COLORS.INFO = token('--info', SEVERITY_COLORS.INFO);
  for (let i = 0; i < CATEGORY_COLORS.length; i += 1) CATEGORY_COLORS[i] = token(`--chart-${i + 1}`, CATEGORY_COLORS[i]);
}

export function renderCharts(container) {
  destroyCharts();
  clear(container);
  appendNodes(container, h('h1', { class: 'view-title', text: 'Statistics' }));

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
        text: 'Charts appear after an analysis has been run.',
        actions: [h('a', { class: 'btn btn-primary', href: '#/upload', text: 'Upload a log' })],
      }),
    );
    return;
  }
  if (typeof Chart === 'undefined') {
    appendNodes(container, 
      stateBox({
        kind: 'error',
        title: 'Chart library did not load',
        text: 'web/vendor/chart.umd.js could not be loaded, so charts cannot be drawn.',
      }),
    );
    return;
  }
  applyTheme();

  appendNodes(container, 
    h('div', { class: 'view-sub' }, h('span', { class: 'muted', text: view.source }), originBadge(view.origin)),
  );
  const notice = truncationNotice(view, truncationSummary(view));
  if (notice) appendNodes(container, notice);
  const grid = h('div', { class: 'chart-grid' });
  appendNodes(container, grid);

  // 1. Severity distribution (always available)
  {
    const { card, canvas } = chartCard('Severity distribution', `${view.total} entries`);
    grid.append(card);
    const labels = ['ERROR', 'WARNING', 'INFO'];
    const values = labels.map((l) => view.severity[l]);
    draw(
      canvas,
      {
        type: 'doughnut',
        data: { labels, datasets: [{ data: values, backgroundColor: labels.map((l) => SEVERITY_COLORS[l]), borderWidth: 0 }] },
        options: { maintainAspectRatio: false, plugins: { legend: { position: 'bottom' } } },
      },
      `Severity distribution: ${labels.map((l, i) => `${values[i]} ${l.toLowerCase()}`).join(', ')}`,
    );
  }

  // 2. Failure category distribution (from findings)
  {
    const rows = categoryDistribution(view);
    if (rows.length === 0) {
      grid.append(unsupported('Failure categories', 'No failure patterns were detected, so there are no categories to chart.'));
    } else {
      const { card, canvas } = chartCard('Failure categories', 'Matching log lines per category');
      grid.append(card);
      draw(
        canvas,
        {
          type: 'bar',
          data: {
            labels: rows.map((r) => r.label),
            datasets: [{ label: 'Matching lines', data: rows.map((r) => r.count), backgroundColor: rows.map((_, i) => CATEGORY_COLORS[i % CATEGORY_COLORS.length]) }],
          },
          options: {
            indexAxis: 'y',
            maintainAspectRatio: false,
            plugins: { legend: { display: false } },
            scales: { x: { beginAtZero: true, ticks: { precision: 0 } } },
          },
        },
        `Failure categories: ${rows.map((r) => `${r.label} ${r.count}`).join(', ')}`,
      );
    }
  }

  // 3. Errors and warnings per source (needs the entries array)
  {
    const { rows } = problemsBySource(view);
    if (rows.length === 0) {
      grid.append(unsupported('Errors and warnings by source', view.entriesTruncated ? 'None of the returned entries is an error or warning.' : 'This log has no errors or warnings.'));
    } else {
      const { card, canvas } = chartCard('Errors and warnings by source', entriesNote(view));
      grid.append(card);
      draw(
        canvas,
        {
          type: 'bar',
          data: {
            labels: rows.map((r) => r.source),
            datasets: [
              { label: 'ERROR', data: rows.map((r) => r.ERROR), backgroundColor: SEVERITY_COLORS.ERROR },
              { label: 'WARNING', data: rows.map((r) => r.WARNING), backgroundColor: SEVERITY_COLORS.WARNING },
            ],
          },
          options: {
            indexAxis: 'y',
            maintainAspectRatio: false,
            scales: { x: { stacked: true, beginAtZero: true, ticks: { precision: 0 } }, y: { stacked: true } },
            plugins: { legend: { position: 'bottom' } },
          },
        },
        `Errors and warnings by source: ${rows.map((r) => `${r.source} ${r.ERROR} errors ${r.WARNING} warnings`).join('; ')}`,
      );
    }
  }

  // 4. Event timeline (only with absolute timestamps)
  {
    const timeline = buildTimeline(view);
    if (!timeline.supported) {
      grid.append(unsupported('Event timeline', timeline.reason));
    } else {
      const { card, canvas } = chartCard('Event timeline', `Events per ${timeline.bucketName} (UTC)${timeline.skipped ? ` · ${timeline.skipped} entries without a timestamp omitted` : ''}${entriesNote(view) ? ` · ${entriesNote(view)}` : ''}`);
      card.classList.add('wide');
      grid.append(card);
      draw(
        canvas,
        {
          type: 'bar',
          data: {
            labels: timeline.labels,
            datasets: ['ERROR', 'WARNING', 'INFO'].map((sev) => ({ label: sev, data: timeline.series[sev], backgroundColor: SEVERITY_COLORS[sev] })),
          },
          options: {
            maintainAspectRatio: false,
            scales: { x: { stacked: true }, y: { stacked: true, beginAtZero: true, ticks: { precision: 0 } } },
            plugins: { legend: { position: 'bottom' } },
          },
        },
        `Event timeline across ${timeline.labels.length} time buckets`,
      );
    }
  }
}
