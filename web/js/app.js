// Application shell: routing, navigation, header status, settings dialog.
//
// To add a dashboard section: create a module exporting render(container) and
// add one entry to ROUTES below. Nothing else needs to change.

import { renderAdmin } from './admin.js';
import { getAuthConfig, me } from './api.js';
import { renderAccount, renderLogin, renderRegister, renderReset, setSignInNotice, signOut } from './auth.js';
import { destroyCharts, renderCharts } from './charts.js';
import { renderCompare, resetCompare } from './compare.js';
import { approvedRemoteOrigin, getConfig, parseApiBase, setConfig } from './config.js';
import { renderDashboard } from './dashboard.js';
import { renderDiagnostics } from './diagnostics.js';
import { renderHistory, resetHistory } from './history.js';
import { renderReports, resetReports } from './reports.js';
import { renderResults } from './results.js';
import { accountsRequired, currentUser, endSession, getAuthSettings, onSessionChange, resetAuthSettings, setAuthSettings, updateUser } from './session.js';
import { forgetLast, refreshLimits, resetFilters, restoreLast, state, subscribe } from './state.js';
import { initTheme, onThemeChange } from './theme.js';
import { themeControl } from './components/theme-control.js';
import { renderUpload, resetUpload } from './upload.js';
import { button, clear, describeError, h, originBadge, stateBox } from './ui.js';

// scope: 'data' = the analyzer pages, 'guest' = sign-in screens, 'user' = signed-in account page, 'admin' = administrators.
const ROUTES = [
  { id: 'dashboard', label: 'Dashboard', render: renderDashboard, scope: 'data' },
  { id: 'upload', label: 'Upload log', render: renderUpload, scope: 'data' },
  { id: 'history', label: 'History', render: renderHistory, scope: 'data' },
  { id: 'results', label: 'Log entries', render: renderResults, scope: 'data' },
  { id: 'diagnostics', label: 'Diagnostics', render: renderDiagnostics, scope: 'data' },
  { id: 'charts', label: 'Statistics', render: renderCharts, scope: 'data' },
  { id: 'reports', label: 'Reports', render: renderReports, scope: 'data' },
  { id: 'compare', label: 'Compare', render: renderCompare, scope: 'data' },
  { id: 'login', label: 'Sign in', render: renderLogin, scope: 'guest' },
  { id: 'register', label: 'Create account', render: renderRegister, scope: 'guest' },
  { id: 'reset', label: 'Reset password', render: renderReset, scope: 'guest', hidden: true },
  { id: 'account', label: 'Account', render: renderAccount, scope: 'user' },
  { id: 'admin', label: 'Administration', render: renderAdmin, scope: 'admin' },
];

// Accounts are used only in live mode when the backend says auth_mode is "required".
let authReady = false; // false until GET /api/auth/config has been asked (or failed) for the current settings

/** May the current visitor see this route? Without accounts only the analyzer pages exist. */
function allowed(route) {
  if (!accountsRequired()) return route.scope === 'data';
  const user = currentUser();
  if (!user) return route.scope === 'guest' && (route.id !== 'register' || getAuthSettings().registration === 'open');
  return route.scope === 'data' || route.scope === 'user' || (route.scope === 'admin' && user.role === 'admin');
}

function homeRoute() {
  return accountsRequired() && !currentUser() ? ROUTES.find((r) => r.id === 'login') : ROUTES[0];
}

const $ = (selector) => document.querySelector(selector);

function currentRoute() {
  const id = location.hash.replace(/^#\/?/, '') || 'dashboard';
  const wanted = ROUTES.find((r) => r.id === id);
  if (wanted && (!authReady || allowed(wanted))) return wanted;
  const fallback = homeRoute();
  // Keep the address bar honest about what is shown, without adding a history entry.
  if (authReady && location.hash !== `#/${fallback.id}`) history.replaceState(null, '', `#/${fallback.id}`);
  return fallback;
}

function renderNav() {
  const nav = $('#nav');
  clear(nav);
  const active = currentRoute().id;
  for (const route of authReady ? ROUTES.filter((r) => allowed(r) && !r.hidden) : ROUTES.filter((r) => r.scope === 'data')) {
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
  if (!authReady && getConfig().mode === 'live') {
    // Do not call the API before we know whether it wants a sign-in.
    clear(main);
    main.append(stateBox({ kind: 'loading', title: 'Checking the backend…' }));
    return;
  }
  main.dataset.route = route.id; // lets late async results check that their page is still the one on screen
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
    banner.append(h('strong', { id: 'insecure-page', text: 'NOT ENCRYPTED' }), ` — this page and its backend are reached over plain http at ${location.host}, not on this computer. Logs you upload and the results can be read by others on the network. ${accountsRequired() ? 'A password or sign-in token sent from this page can be read too.' : 'There is no sign-in either.'}`);
  } else {
    banner.classList.remove('is-blocked');
  }

  if (accountsRequired() && currentUser()) {
    const user = currentUser();
    status.append(
      h('span', { class: 'user-chip', id: 'user-chip', title: user.email, text: user.email }),
      h('button', { type: 'button', class: 'btn btn-secondary btn-sm', id: 'signout-header', text: 'Sign out', onClick: signOut }),
    );
  }

  const label = $('#current-label');
  label.textContent = state.current ? `Analysis: ${state.current.source}` : 'No analysis loaded';
}

async function loadAuthSettings() {
  try {
    setAuthSettings(await getAuthConfig());
  } catch {
    resetAuthSettings(); // unknown: behave as without accounts; the analyzer pages show their own errors
  }
  if (!accountsRequired()) endSession('settings'); // a stored sign-in means nothing without accounts
  else if (currentUser()) {
    // A stored sign-in may be stale: ask the backend who this is now (its role may have changed).
    // A 401 ends the session inside request(); any other failure keeps what we have.
    try {
      updateUser(await me());
    } catch {
      /* keep the stored user; the next call will say if the token is no good */
    }
  }
  authReady = true;
}

async function checkHealth() {
  if (getConfig().mode !== 'live') {
    await refreshLimits(); // mock mode reads the recorded health response
    resetAuthSettings();
    authReady = true;
    renderHeader('mock');
    return { ok: true };
  }
  renderHeader('checking');
  const outcome = await refreshLimits(); // GET /api/health: reachability and upload limits
  if (outcome.ok) await loadAuthSettings();
  else {
    resetAuthSettings();
    authReady = true;
  }
  renderHeader(outcome.ok ? 'ok' : 'down');
  renderView();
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
  // Theme choice: applies at once and is not part of Save. Release its subscription when the dialog closes.
  const theme = themeControl();
  dialog.addEventListener('close', theme.destroy, { once: true });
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
    endSession('settings'); // a sign-in belongs to one backend address
    authReady = false;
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
    theme.element,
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
  initTheme();
  // Charts paint colours into a <canvas> when they are drawn, so they must be redrawn on a theme change.
  // Every other view is plain DOM styled by CSS variables and updates by itself.
  onThemeChange(() => {
    if (currentRoute().id === 'charts') renderView();
  });
  $('#settings-btn').addEventListener('click', openSettings);
  setupMobileNav();
  onSessionChange((session, reason) => {
    // Another person (or no one) is now using the page: nothing from the last session may stay on screen.
    state.current = null;
    state.error = null;
    forgetLast();
    resetFilters();
    resetUpload(); // a file one person chose must not be offered to the next
    resetCompare(); // nor their two chosen logs, uploaded ids or comparison result
    resetReports(); // nor a report text kept from their last analysis
    resetHistory(); // nor their saved-analysis list, page, notices or a list still being fetched
    if (reason === 'expired') setSignInNotice('Your sign-in ended. Please sign in again.');
    renderHeader();
    if (reason === 'signed-in') return; // the sign-in form moves on to the dashboard itself
    if (location.hash !== '#/login' && accountsRequired()) location.hash = '#/login';
    else renderView();
  });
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
  checkHealth().then(async () => {
    if (!accountsRequired() || currentUser()) await restoreLast();
    renderView();
  });
  document.documentElement.dataset.ready = 'true';
}

boot();
