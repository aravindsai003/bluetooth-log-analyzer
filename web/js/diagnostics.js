// Diagnostics view: detected Bluetooth issues grouped by category.
// Only findings and categories returned by the backend are shown.

import { categoryLabel } from './model.js';
import { state } from './state.js';
import { clear, describeError, h, originBadge, redactionBadge, severityBadge, stateBox, warningsBox } from './ui.js';

function entryLine(entry) {
  if (!entry) return '—';
  const stamp = entry.timestamp ? `[${entry.timestamp}] ` : '';
  const src = entry.source ? `${entry.source}: ` : '';
  return `${stamp}${src}${entry.message}`;
}

function findingCard(finding, view) {
  const canJump = Boolean(finding.category);
  return h(
    'article',
    { class: 'finding', dataset: { rule: finding.rule } },
    h(
      'header',
      { class: 'finding-head' },
      severityBadge(finding.severity),
      h('h3', { text: finding.title }),
      h('span', { class: 'count-pill', text: `${finding.count}×` }),
    ),
    h('p', { class: 'muted small', text: `Rule: ${finding.rule}` }),
    h('div', { class: 'advice' }, h('strong', { text: 'Suggested first step' }), h('p', { text: finding.advice || 'No advice provided by the backend.' })),
    h(
      'dl',
      { class: 'kv compact' },
      h('dt', { text: 'First seen' }),
      h('dd', { class: 'mono', text: entryLine(finding.firstSeen) }),
      finding.lastSeen ? h('dt', { text: 'Last seen' }) : null,
      finding.lastSeen ? h('dd', { class: 'mono', text: entryLine(finding.lastSeen) }) : null,
    ),
    canJump
      ? h('a', {
          class: 'btn btn-secondary',
          href: '#/results',
          text: 'Show matching entries',
          onClick: () => {
            state.filters.category = finding.category;
            state.filters.query = '';
            state.filters.severities.clear();
          },
        })
      : null,
  );
}

export function renderDiagnostics(container) {
  clear(container);
  container.append(h('h1', { class: 'view-title', text: 'Bluetooth diagnostics' }));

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
        text: 'Run an analysis to see detected Bluetooth issues.',
        actions: [h('a', { class: 'btn btn-primary', href: '#/upload', text: 'Upload a log' })],
      }),
    );
    return;
  }

  container.append(
    ...[
      h('div', { class: 'view-sub' }, h('span', { class: 'muted', text: view.source }), originBadge(view.origin), redactionBadge(view)),
      warningsBox(view), // null when there are no warnings; append(null) would print "null"
    ].filter(Boolean),
  );

  if (view.findings.length === 0) {
    container.append(
      stateBox({
        kind: 'success',
        title: 'No known failure patterns detected',
        text: 'The analyzer found none of its known Bluetooth failure patterns in this log. That does not prove the log is healthy; check the entries view for errors and warnings.',
      }),
    );
    return;
  }

  const groups = new Map();
  for (const finding of view.findings) {
    const key = finding.category ?? 'uncategorised';
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(finding);
  }

  for (const [category, findings] of groups) {
    container.append(
      h(
        'section',
        { class: 'category-group', dataset: { category } },
        h('h2', { text: categoryLabel(category) }),
        h('div', { class: 'finding-grid' }, findings.map((f) => findingCard(f, view))),
      ),
    );
  }
}
