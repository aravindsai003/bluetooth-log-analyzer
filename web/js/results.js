// Results view: searchable, filterable, sortable table of log entries.

import { categoriesIn, categoryLabel, filterEntries, SEVERITIES, sortEntries, truncationSummary } from './model.js';
import { state } from './state.js';
import { appendNodes, clear, describeError, h, originBadge, redactionBadge, severityBadge, stateBox, truncationNotice, unmaskedNotice, warningsBox } from './ui.js';

const PAGE = 200;

const COLUMNS = [
  ['index', '#'],
  ['severity', 'Severity'],
  ['timestamp', 'Timestamp'],
  ['source', 'Source'],
  ['category', 'Category'],
  ['message', 'Message'],
];

export function renderResults(container) {
  clear(container);
  appendNodes(container, h('h1', { class: 'view-title', text: 'Log entries' }));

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
        text: 'Run an analysis first.',
        actions: [h('a', { class: 'btn btn-primary', href: '#/upload', text: 'Upload a log' })],
      }),
    );
    return;
  }

  const f = state.filters;
  let shown = PAGE;

  appendNodes(container, 
    h(
      'div',
      { class: 'view-sub' },
      h('span', { class: 'muted', text: view.source }),
      originBadge(view.origin),
      redactionBadge(view),
    ),
    truncationNotice(view, truncationSummary(view)),
    unmaskedNotice(view),
    warningsBox(view),
  );

  const search = h('input', {
    type: 'search',
    id: 'search',
    class: 'input',
    placeholder: 'Search entries…',
    'aria-label': 'Search log entries',
    value: f.query,
    onInput: (event) => {
      f.query = event.target.value;
      shown = PAGE;
      drawTable();
    },
  });

  const chips = SEVERITIES.map((sev) => {
    const total = view.entries.filter((e) => e.severity === sev).length;
    const chip = h('button', {
      type: 'button',
      class: `chip sev-${sev.toLowerCase()}${f.severities.has(sev) ? ' is-on' : ''}`,
      'aria-pressed': String(f.severities.has(sev)),
      dataset: { severity: sev },
      text: `${sev} ${total}`,
      onClick: () => {
        if (f.severities.has(sev)) f.severities.delete(sev);
        else f.severities.add(sev);
        chip.classList.toggle('is-on', f.severities.has(sev));
        chip.setAttribute('aria-pressed', String(f.severities.has(sev)));
        shown = PAGE;
        drawTable();
      },
    });
    return chip;
  });

  const categories = categoriesIn(view);
  const categorySelect = h(
    'select',
    {
      id: 'category-filter',
      class: 'input',
      'aria-label': 'Filter by category',
      disabled: categories.length === 0,
      onChange: (event) => {
        f.category = event.target.value;
        shown = PAGE;
        drawTable();
      },
    },
    h('option', { value: '', text: 'All categories' }),
    categories.map((c) => h('option', { value: c, selected: f.category === c, text: categoryLabel(c) })),
  );

  const sortSelect = h(
    'select',
    {
      id: 'sort-select',
      class: 'input',
      'aria-label': 'Sort entries',
      onChange: (event) => {
        const [key, dir] = event.target.value.split(':');
        f.sortKey = key;
        f.sortDir = dir;
        drawTable();
      },
    },
    [
      ['index:asc', 'Log order'],
      ['severity:asc', 'Severity (worst first)'],
      ['severity:desc', 'Severity (mildest first)'],
      ['timestamp:asc', 'Timestamp (oldest first)'],
      ['timestamp:desc', 'Timestamp (newest first)'],
      ['source:asc', 'Source A→Z'],
      ['category:asc', 'Category A→Z'],
    ].map(([value, label]) => h('option', { value, selected: value === `${f.sortKey}:${f.sortDir}`, text: label })),
  );

  const clearBtn = h('button', {
    type: 'button',
    class: 'btn btn-secondary',
    id: 'clear-filters',
    text: 'Clear filters',
    onClick: () => {
      f.query = '';
      f.severities.clear();
      f.category = '';
      renderResults(container);
      container.querySelector('#clear-filters')?.focus();
    },
  });

  appendNodes(container, 
    h('div', { class: 'toolbar' }, search, h('div', { class: 'chips', role: 'group', 'aria-label': 'Severity filters' }, chips), categorySelect, sortSelect, clearBtn),
  );

  const counter = h('p', { class: 'muted small', id: 'result-count', 'aria-live': 'polite' });
  const tableHost = h('div', { class: 'table-wrap' });
  appendNodes(container, counter, tableHost);

  function drawTable() {
    const filtered = sortEntries(filterEntries(view.entries, f), f.sortKey, f.sortDir);
    counter.textContent = `Showing ${Math.min(shown, filtered.length)} of ${filtered.length} matching entries (${view.entries.length} loaded${view.entriesTruncated ? ` of ${view.entriesTotal.toLocaleString('en-US')} in the log` : ''}).`;
    clear(tableHost);

    if (view.entries.length === 0) {
      tableHost.append(stateBox({ kind: 'empty', title: 'No entries', text: 'The analysis returned no log entries.' }));
      return;
    }
    if (filtered.length === 0) {
      tableHost.append(
        stateBox({ kind: 'empty', title: 'No entries match', text: 'Try a different search or clear the filters.' }),
      );
      return;
    }

    const head = h(
      'tr',
      {},
      COLUMNS.map(([key, label]) => {
        const sortable = key !== 'message';
        const active = f.sortKey === key;
        const th = h('th', { scope: 'col', 'aria-sort': active ? (f.sortDir === 'asc' ? 'ascending' : 'descending') : 'none' });
        if (!sortable) {
          th.textContent = label;
          return th;
        }
        th.append(
          h('button', {
            type: 'button',
            class: 'th-btn',
            dataset: { key },
            text: `${label}${active ? (f.sortDir === 'asc' ? ' ▲' : ' ▼') : ''}`,
            onClick: () => {
              if (f.sortKey === key) f.sortDir = f.sortDir === 'asc' ? 'desc' : 'asc';
              else {
                f.sortKey = key;
                f.sortDir = 'asc';
              }
              renderResults(container);
              // The view is rebuilt: put keyboard focus back on the header that was used.
              container.querySelector(`.th-btn[data-key="${key}"]`)?.focus();
            },
          }),
        );
        return th;
      }),
    );

    const rows = filtered.slice(0, shown).map((e) =>
      h(
        'tr',
        { class: `row-${e.severity.toLowerCase()}` },
        h('td', { class: 'num', text: String(e.index + 1) }),
        h('td', {}, severityBadge(e.severity)),
        h('td', { class: 'mono nowrap', text: e.timestamp ?? '—' }),
        h('td', { text: e.source ?? '—' }),
        h('td', { text: e.categories.length ? e.categories.map(categoryLabel).join(', ') : '—' }),
        h('td', { class: 'mono msg', text: e.message }),
      ),
    );

    tableHost.append(h('table', { class: 'table', id: 'entries-table' }, h('thead', {}, head), h('tbody', {}, rows)));

    if (filtered.length > shown) {
      tableHost.append(
        h('button', {
          type: 'button',
          class: 'btn btn-secondary show-more',
          text: `Show ${Math.min(PAGE, filtered.length - shown)} more`,
          onClick: () => {
            shown += PAGE;
            drawTable();
            // The clicked button was replaced: keep focus on the next "Show more", or on the table when all rows are shown.
            const next = tableHost.querySelector('.show-more') ?? tableHost.querySelector('table');
            if (next && !next.hasAttribute('tabindex') && next.tagName === 'TABLE') next.setAttribute('tabindex', '-1');
            next?.focus();
          },
        }),
      );
    }
  }

  drawTable();
}
