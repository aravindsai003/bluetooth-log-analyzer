// Application shell: routing, navigation, header status, settings dialog.
//
// To add a dashboard section: create a module exporting render(container) and
// add one entry to ROUTES below. Nothing else needs to change.

import { destroyCharts, renderCharts } from './charts.js';
import { approvedRemoteOrigin, getConfig, parseApiBase, setConfig } from './config.js';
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
      }),
    );
  }
}

// After the user navigates, move focus to the new view's heading so keyboard users start at
// the top of the page and screen readers announce where they are. Only on a real route change:
// re-renders caused by state changes must not steal focus from what the user is doing.
function focusView() {
  const target = $('#main h1') ?? $('#main');
  if (!target) return;
  if (!target.hasAttribute('tabindex')) target.setAttribute('tabindex', '-1');
  target.focus({ preventScroll: true });
  window.scrollTo(0, 0);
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
  const { mode, apiBase, apiIssue, apiKind, pageUnencrypted } = getConfig();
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
    const text = apiIssue
      ? 'API address blocked · nothing is sent'
      : healthState === 'ok' ? `Backend OK · ${where}` : healthState === 'checking' ? 'Checking backend…' : `Backend unreachable · ${where}`;
    status.append(h('span', { class: `health health-${apiIssue ? 'down' : healthState}`, id: 'health', text }));
    if (!apiIssue && apiKind === 'remote') {
      status.append(h('span', { class: 'badge badge-remote', id: 'remote-badge', title: 'Your logs are sent to this server, not to this computer', text: 'REMOTE API' }));
    }
  }
  // Live mode must say plainly when the API address is not being used.
  if (mode === 'live' && apiIssue) {
    banner.hidden = false;
    banner.classList.add('is-blocked');
    banner.append(h('strong', { text: 'API ADDRESS BLOCKED' }), ` — ${apiIssue.message} `, h('a', { href: '#settings', onClick: (event) => { event.preventDefault(); openSettings(); }, text: 'Open settings' }));
  } else if (mode === 'live' && pageUnencrypted && apiKind === 'same-origin') {
    banner.hidden = false;
    banner.classList.add('is-blocked');
    banner.append(h('strong', { id: 'insecure-page', text: 'NOT ENCRYPTED' }), ` — this page and its backend are reached over plain http at ${location.host}, not on this computer. Logs you upload and the results can be read by others on the network. There is no sign-in either.`);
  } else {
    banner.classList.remove('is-blocked');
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
    value: cfg.rawApiBase,
  });
  const result = h('p', { id: 'cfg-result', class: 'small', role: 'status' });
  // Shown only while the typed address is a server other than this computer.
  const approveBox = h('input', { type: 'checkbox', id: 'cfg-approve', checked: parseApiBase(cfg.rawApiBase, location.origin).origin === approvedRemoteOrigin() });
  const approveRow = h('label', { class: 'check notice notice-privacy', id: 'cfg-approve-row', hidden: true }, approveBox, h('span', { id: 'cfg-approve-text' }));
  let approvedFor = parseApiBase(cfg.rawApiBase, location.origin).origin;
  const syncApprove = () => {
    const parsed = parseApiBase(base.value, location.origin);
    // An approval is for one origin only: typing another address clears the box.
    if (parsed.origin !== approvedFor) approveBox.checked = false;
    approvedFor = parsed.origin;
    const remote = parsed.ok && parsed.kind === 'remote';
    approveRow.hidden = !remote;
    if (remote) approveRow.querySelector('#cfg-approve-text').textContent = `I trust ${parsed.origin} with my logs. Uploaded logs and results will be sent to that server, not kept on this computer.`;
  };

  const save = async (test) => {
    const saved = setConfig({ mode: mode.value, apiBase: base.value, approveRemote: approveBox.checked });
    if (!saved.ok) {
      result.textContent = saved.message;
      result.className = 'small error-text';
      return;
    }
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
    h('p', { class: 'muted small', text: 'Empty means the server that served this page. http://localhost and http://127.0.0.1 are fine. Any other server must use https:// and needs your approval here, because your logs are sent to it. If the backend runs on a different origin it must allow CORS for this page. See README.md.' }),
    approveRow,
    result,
    h('div', { class: 'state-actions' }, button('Save', { kind: 'primary', id: 'cfg-save', onClick: () => save(false) }), button('Save and test connection', { id: 'cfg-test', onClick: () => save(true) }), button('Close', { onClick: () => dialog.close() })),
  );
  base.addEventListener('input', syncApprove);
  syncApprove();
  dialog.showModal();
}

// ---- Mobile navigation drawer -------------------------------------------------
// Below 860px the sidebar is a drawer under the top bar. The Menu button reports its state
// (aria-expanded), Escape and a click outside close it, and it closes when the window becomes wide.

function setupMobileNav() {
  const menu = $('#menu-btn');
  const bar = $('.topbar');
  const phone = globalThis.matchMedia?.('(max-width: 860px)');
  const sidebar = $('#sidebar');
  // A closed drawer is off-screen: make it inert so keyboard and screen readers skip it.
  const syncInert = () => {
    sidebar.inert = Boolean(phone?.matches) && !document.body.classList.contains('nav-open');
  };
  const setOpen = (open, { restoreFocus = false } = {}) => {
    document.body.classList.toggle('nav-open', open);
    menu.setAttribute('aria-expanded', String(open));
    syncInert();
    if (!open && restoreFocus) menu.focus();
  };
  const measure = () => document.documentElement.style.setProperty('--topbar-h', `${bar.offsetHeight}px`);
  measure();
  if (globalThis.ResizeObserver) new ResizeObserver(measure).observe(bar);
  menu.addEventListener('click', () => setOpen(!document.body.classList.contains('nav-open')));
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && document.body.classList.contains('nav-open')) setOpen(false, { restoreFocus: true });
  });
  document.addEventListener('click', (event) => {
    if (document.body.classList.contains('nav-open') && !event.target.closest('#sidebar, #menu-btn')) setOpen(false);
  });
  phone?.addEventListener?.('change', () => setOpen(false)); // crossing 860px either way: closed, inert only on phones
  syncInert();
  // choosing a section closes the drawer (renderNav sets the same class off; keep the attribute in step)
  $('#nav').addEventListener('click', () => setOpen(false));
}

// ---- Boot ---------------------------------------------------------------------

function boot() {
  $('#settings-btn').addEventListener('click', openSettings);
  setupMobileNav();
  let shownRoute = currentRoute().id;
  window.addEventListener('hashchange', () => {
    renderView();
    if (currentRoute().id !== shownRoute) {
      shownRoute = currentRoute().id;
      focusView();
    }
  });
  subscribe(() => {
    renderHeader();
    renderView();
  });

  renderView();
  checkHealth().then(() => restoreLast());
  document.documentElement.dataset.ready = 'true';
}

boot();
