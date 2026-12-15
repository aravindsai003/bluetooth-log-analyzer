// Application shell: routing, navigation, header status, settings dialog.
//
// To add a dashboard section: create a module exporting render(container) and
// add one entry to ROUTES below. Nothing else needs to change.

import { destroyCharts, renderCharts } from './charts.js';
import { getConfig, setConfig } from './config.js';
import { renderDashboard } from './dashboard.js';
import { renderDiagnostics } from './diagnostics.js';
import { renderHistory } from './history.js';
import { renderReports } from './reports.js';
import { renderResults } from './results.js';
import { refreshLimits, restoreLast, state, subscribe } from './state.js';
import { renderUpload } from './upload.js';
import { button, clear, describeError, h, originBadge } from './ui.js';

const ROUTES = [
  { id: 'dashboard', label: 'Dashboard', render: renderDashboard },
  { id: 'upload', label: 'Upload log', render: renderUpload },
  { id: 'history', label: 'History', render: renderHistory },
  { id: 'results', label: 'Log entries', render: renderResults },
  { id: 'diagnostics', label: 'Diagnostics', render: renderDiagnostics },
  { id: 'charts', label: 'Statistics', render: renderCharts },
  { id: 'reports', label: 'Reports', render: renderReports },
];

const $ = (selector) => document.querySelector(selector);

function currentRoute() {
  const id = location.hash.replace(/^#\/?/, '') || 'dashboard';
  return ROUTES.find((r) => r.id === id) ?? ROUTES[0];
}

function renderNav() {
  const nav = $('#nav');
  clear(nav);
  const active = currentRoute().id;
  for (const route of ROUTES) {
    nav.append(
      h('a', {
        href: `#/${route.id}`,
        class: `nav-link${route.id === active ? ' is-active' : ''}`,
        'aria-current': route.id === active ? 'page' : null,
        dataset: { route: route.id },
        text: route.label,
        onClick: () => document.body.classList.remove('nav-open'),
      }),
    );
  }
}

function renderView() {
  const route = currentRoute();
  const main = $('#main');
  destroyCharts();
  renderNav();
  document.title = `${route.label} · Bluetooth Log Analyzer`;
  route.render(main);
}

let lastHealth = 'mock'; // 'mock' | 'checking' | 'ok' | 'down'

function renderHeader(healthState = lastHealth) {
  lastHealth = healthState;
  const { mode, apiBase } = getConfig();
  const status = $('#status');
  clear(status);

  const banner = $('#mode-banner');
  clear(banner);
  banner.hidden = mode !== 'mock';
  if (mode === 'mock') {
    banner.append(
      h('strong', { text: 'MOCK MODE' }),
      ' — everything shown comes from bundled sample fixtures, not from your logs or the backend. ',
      h('a', { href: '#settings', onClick: (event) => { event.preventDefault(); openSettings(); }, text: 'Switch to live' }),
    );
  }

  status.append(originBadge(mode === 'mock' ? 'mock' : 'live'));
  if (mode === 'live') {
    const where = apiBase || location.origin;
    const text =
      healthState === 'ok' ? `Backend OK · ${where}` : healthState === 'checking' ? 'Checking backend…' : `Backend unreachable · ${where}`;
    status.append(h('span', { class: `health health-${healthState}`, id: 'health', text }));
  }

  const label = $('#current-label');
  label.textContent = state.current ? `Analysis: ${state.current.source}` : 'No analysis loaded';
}

async function checkHealth() {
  if (getConfig().mode !== 'live') {
    await refreshLimits(); // mock mode reads the recorded health response
    renderHeader('mock');
    return { ok: true };
  }
  renderHeader('checking');
  const outcome = await refreshLimits(); // GET /api/health: reachability and upload limits
  renderHeader(outcome.ok ? 'ok' : 'down');
  return outcome;
}

// ---- Settings dialog --------------------------------------------------------

function openSettings() {
  const dialog = $('#settings');
  const body = $('#settings-body');
  clear(body);
  const cfg = getConfig();
  const params = new URLSearchParams(location.search);
  const overridden = params.has('mode') || params.has('api');

  const mode = h(
    'select',
    { id: 'cfg-mode', class: 'input' },
    h('option', { value: 'mock', selected: cfg.mode === 'mock', text: 'Mock (bundled sample data)' }),
    h('option', { value: 'live', selected: cfg.mode === 'live', text: 'Live (Python backend)' }),
  );
  const base = h('input', {
    id: 'cfg-base',
    class: 'input',
    type: 'url',
    placeholder: 'empty = same origin, or http://localhost:8000',
    value: cfg.apiBase,
  });
  const result = h('p', { id: 'cfg-result', class: 'small', role: 'status' });

  const save = async (test) => {
    setConfig({ mode: mode.value, apiBase: base.value });
    state.current = null;
    state.error = null;
    result.textContent = '';
    if (test) {
      result.textContent = 'Testing…';
      const outcome = await checkHealth();
      if (outcome.ok) {
        result.textContent = getConfig().mode === 'mock' ? 'Mock mode saved.' : 'Connected: GET /api/health returned ok.';
        result.className = 'small ok-text';
      } else {
        const { title, text } = describeError(outcome.error);
        result.textContent = `${title}: ${text}`;
        result.className = 'small error-text';
        return;
      }
    } else {
      await checkHealth();
    }
    await restoreLast();
    renderView();
    renderHeader();
    if (!test) dialog.close();
  };

  body.append(
    overridden ? h('p', { class: 'notice', text: 'The page URL contains ?mode= or ?api=, which overrides these settings until you remove it.' }) : null,
    h('label', { for: 'cfg-mode', text: 'Data source' }),
    mode,
    h('label', { for: 'cfg-base', text: 'API base URL' }),
    base,
    h('p', { class: 'muted small', text: 'If the backend runs on a different origin it must allow CORS for this page. See README.md.' }),
    result,
    h('div', { class: 'state-actions' }, button('Save', { kind: 'primary', id: 'cfg-save', onClick: () => save(false) }), button('Save and test connection', { id: 'cfg-test', onClick: () => save(true) }), button('Close', { onClick: () => dialog.close() })),
  );
  dialog.showModal();
}

// ---- Boot ---------------------------------------------------------------------

function boot() {
  $('#settings-btn').addEventListener('click', openSettings);
  $('#menu-btn').addEventListener('click', () => document.body.classList.toggle('nav-open'));
  window.addEventListener('hashchange', renderView);
  subscribe(() => {
    renderHeader();
    renderView();
  });

  renderView();
  checkHealth().then(() => restoreLast());
  document.documentElement.dataset.ready = 'true';
}

boot();
