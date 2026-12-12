// Results view: searchable, filterable, sortable table of log entries.

import { categoriesIn, categoryLabel, filterEntries, SEVERITIES, sortEntries } from './model.js';
import { state } from './state.js';
import { clear, describeError, h, originBadge, severityBadge, stateBox } from './ui.js';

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
  container.append(h('h1', { class: 'view-title', text: 'Log entries' }));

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
        text: 'Run an analysis first.',
        actions: [h('a', { class: 'btn btn-primary', href: '#/upload', text: 'Upload a log' })],
      }),
    );
    return;
  }

  const f = state.filters;
  let shown = PAGE;

  container.append(
    h(
      'div',
      { class: 'view-sub' },
      h('span', { class: 'muted', text: view.source }),
      originBadge(view.origin),
    ),
  );

  if (!view.entriesComplete) {
    container.append(
      h('div', { class: 'notice', id: 'partial-notice', role: 'note' },
        h('strong', { text: 'Partial data. ' }),
        'The backend response has no full entries list, so only the first error entries it returned are shown. Warnings, info events and categories per line need the entries array requested in API_CONTRACT.md.'),
    );
  }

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
      disabled: !view.entriesComplete || categories.length === 0,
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
    },
  });

  container.append(
    h('div', { class: 'toolbar' }, search, h('div', { class: 'chips', role: 'group', 'aria-label': 'Severity filters' }, chips), categorySelect, sortSelect, clearBtn),
  );

  const counter = h('p', { class: 'muted small', id: 'result-count', 'aria-live': 'polite' });
  const tableHost = h('div', { class: 'table-wrap' });
  container.append(counter, tableHost);

  function drawTable() {
    const filtered = sortEntries(filterEntries(view.entries, f), f.sortKey, f.sortDir);
    counter.textContent = `Showing ${Math.min(shown, filtered.length)} of ${filtered.length} matching entries (${view.entries.length} loaded).`;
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
            text: `${label}${active ? (f.sortDir === 'asc' ? ' ▲' : ' ▼') : ''}`,
            onClick: () => {
              if (f.sortKey === key) f.sortDir = f.sortDir === 'asc' ? 'desc' : 'asc';
              else {
                f.sortKey = key;
                f.sortDir = 'asc';
              }
              renderResults(container);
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
          },
        }),
      );
    }
  }

  drawTable();
}
