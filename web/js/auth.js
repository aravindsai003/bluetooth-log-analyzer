// Account screens: sign in, create account, password reset, and the account page.
// Only used when the backend reports auth_mode "required" (docs/api-contract.md section 3.7).
// Passwords stay in the form fields: they are never stored, logged, put in a URL or echoed in a message.

import { changePassword, confirmPasswordReset, login, logout, register, requestPasswordReset } from './api.js';
import { currentUser, endSession, getAuthSettings, startSession } from './session.js';
import { getConfig } from './config.js';
import { displayName } from './safe.js';
import { appendNodes, button, clear, describeError, h, stateBox } from './ui.js';

let notice = null; // one-time message shown above the next sign-in form

/** Called by the app when a session ended on its own (expired token, settings change). */
export function setSignInNotice(text) {
  notice = text;
}

// ---- form pieces ------------------------------------------------------------------------------------------

function field(id, label, { type = 'text', autocomplete, hint, maxLength } = {}) {
  const input = h('input', { id, class: 'input', type, name: id, autocomplete, required: true, maxlength: maxLength, 'aria-describedby': `${id}-error${hint ? ` ${id}-hint` : ''}`, spellcheck: type === 'text' ? 'false' : null });
  const error = h('p', { id: `${id}-error`, class: 'small error-text field-error', hidden: true });
  const wrap = h('div', { class: 'field' }, h('label', { for: id, text: label }), input, hint ? h('p', { id: `${id}-hint`, class: 'muted small', text: hint }) : null, error);
  return { wrap, input, error };
}

function setFieldError(f, message) {
  f.error.textContent = message || '';
  f.error.hidden = !message;
  if (message) f.input.setAttribute('aria-invalid', 'true');
  else f.input.removeAttribute('aria-invalid');
}

/**
 * A form with a polite busy state and one place for a form-level error.
 * fields: {name: field}. onSubmit(values) may throw; the thrown error is shown (see describe()).
 */
function form({ id, fields, submitLabel, busyLabel, onSubmit, validate }) {
  const summary = h('p', { id: `${id}-error`, class: 'notice notice-error', role: 'alert', tabindex: '-1', hidden: true });
  const submit = button(submitLabel, { kind: 'primary', id: `${id}-submit`, type: 'submit' });
  const el = h('form', { id, class: 'auth-form', novalidate: true }, summary, Object.values(fields).map((f) => f.wrap), h('div', { class: 'state-actions' }, submit));
  let busy = false;

  const showSummary = (text) => {
    summary.textContent = text || '';
    summary.hidden = !text;
  };

  el.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (busy) return;
    showSummary('');
    for (const f of Object.values(fields)) setFieldError(f, '');
    const values = Object.fromEntries(Object.entries(fields).map(([name, f]) => [name, f.input.value]));
    const problem = validate ? validate(values) : null; // {field?, message}
    if (problem) {
      if (problem.field && fields[problem.field]) {
        setFieldError(fields[problem.field], problem.message);
        fields[problem.field].input.focus();
      } else {
        showSummary(problem.message);
        summary.focus();
      }
      return;
    }
    busy = true;
    submit.disabled = true;
    submit.textContent = busyLabel;
    try {
      await onSubmit(values, el);
    } catch (error) {
      const { title, text, detail } = describeError(error);
      const named = error?.details?.field && fields[error.details.field] ? fields[error.details.field] : null;
      if (named) {
        setFieldError(named, text);
        named.input.focus();
      } else {
        showSummary(`${title}. ${text}${detail ? ` ${detail}` : ''}`);
        summary.focus();
      }
    } finally {
      busy = false;
      submit.disabled = false;
      submit.textContent = submitLabel;
    }
  });
  return el;
}

function liveOnlyNotice(container) {
  if (getConfig().mode === 'mock') {
    appendNodes(container, stateBox({ kind: 'empty', title: 'Accounts need a real backend', text: 'Mock mode has no accounts, and nothing here is simulated. Switch to Live mode in Settings.' }));
    return true;
  }
  return false;
}

const emailProblem = (email) => (!email.trim() || !email.includes('@') ? { field: 'email', message: 'Enter your email address.' } : null);

function passwordProblem(name, password) {
  const { passwordMin, passwordMax } = getAuthSettings();
  if (password.length < passwordMin) return { field: name, message: `Use at least ${passwordMin} characters.` };
  if (password.length > passwordMax) return { field: name, message: `Use at most ${passwordMax} characters.` };
  return null;
}

// ---- views -----------------------------------------------------------------------------------------------

export function renderLogin(container) {
  clear(container);
  appendNodes(container, h('h1', { class: 'view-title', text: 'Sign in' }));
  if (liveOnlyNotice(container)) return;
  const settings = getAuthSettings();
  if (notice) {
    // Kept (not consumed) until the next sign-in: a redraw of this page must not make the explanation vanish.
    appendNodes(container, h('p', { class: 'notice', id: 'signin-notice', role: 'status', text: notice }));
  }
  const fields = {
    email: field('email', 'Email', { type: 'email', autocomplete: 'username', maxLength: 320 }),
    password: field('password', 'Password', { type: 'password', autocomplete: 'current-password', maxLength: 512 }),
  };
  const f = form({
    id: 'login-form',
    fields,
    submitLabel: 'Sign in',
    busyLabel: 'Signing in…',
    validate: (v) => emailProblem(v.email) || (!v.password ? { field: 'password', message: 'Enter your password.' } : null),
    onSubmit: async (v) => {
      const result = await login(v.email.trim(), v.password);
      fields.password.input.value = '';
      notice = null;
      startSession({ token: result.token, expiresAt: result.expiresAt, user: result.user }, new URL(getConfig().apiBase || location.origin, location.origin).origin);
      location.hash = '#/dashboard';
    },
  });
  appendNodes(
    container,
    h('section', { class: 'panel auth-panel' }, f, h('p', { class: 'small auth-links' },
      settings.registration === 'open' ? h('a', { href: '#/register', text: 'Create an account' }) : null,
      settings.registration === 'open' && settings.resetAvailable ? ' · ' : null,
      settings.resetAvailable ? h('a', { href: '#/reset', text: 'Forgot your password?' }) : null)),
    h('p', { class: 'muted small', text: 'Your sign-in is kept only in this browser tab and ends when you close it.' }),
  );
}

export function renderRegister(container) {
  clear(container);
  appendNodes(container, h('h1', { class: 'view-title', text: 'Create an account' }));
  if (liveOnlyNotice(container)) return;
  const settings = getAuthSettings();
  if (settings.registration !== 'open') {
    appendNodes(container, stateBox({ kind: 'empty', title: 'Registration is closed', text: 'This server does not allow new accounts to be created from this page. Ask an administrator for an account.', actions: [h('a', { class: 'btn btn-primary', href: '#/login', text: 'Sign in' })] }));
    return;
  }
  const fields = {
    email: field('email', 'Email', { type: 'email', autocomplete: 'username', maxLength: 320 }),
    password: field('password', 'Password', { type: 'password', autocomplete: 'new-password', hint: `${settings.passwordMin} to ${settings.passwordMax} characters. Avoid common passwords and your own name.`, maxLength: settings.passwordMax }),
    confirm: field('confirm', 'Repeat the password', { type: 'password', autocomplete: 'new-password', maxLength: settings.passwordMax }),
  };
  const f = form({
    id: 'register-form',
    fields,
    submitLabel: 'Create account',
    busyLabel: 'Creating account…',
    validate: (v) => emailProblem(v.email) || passwordProblem('password', v.password) || (v.confirm !== v.password ? { field: 'confirm', message: 'The two passwords do not match.' } : null),
    onSubmit: async (v) => {
      await register(v.email.trim(), v.password);
      clear(container);
      appendNodes(container, h('h1', { class: 'view-title', text: 'Create an account' }), h('div', { class: 'state-box state-success', id: 'register-success', role: 'status', tabindex: '-1' }, h('h3', { 'aria-level': '2', text: 'Account created' }), h('p', { text: 'You can sign in now.' }), h('div', { class: 'state-actions' }, h('a', { class: 'btn btn-primary', href: '#/login', text: 'Sign in' }))));
      container.querySelector('#register-success').focus();
    },
  });
  appendNodes(container, h('section', { class: 'panel auth-panel' }, f, h('p', { class: 'small auth-links' }, h('a', { href: '#/login', text: 'Already have an account? Sign in' }))));
}

export function renderReset(container) {
  clear(container);
  appendNodes(container, h('h1', { class: 'view-title', text: 'Reset your password' }));
  if (liveOnlyNotice(container)) return;
  const settings = getAuthSettings();
  if (!settings.resetAvailable) {
    appendNodes(container, stateBox({ kind: 'empty', title: 'Password reset is not set up', text: 'This server cannot send reset codes by email. Ask an administrator to set a new password for you.', actions: [h('a', { class: 'btn btn-primary', href: '#/login', text: 'Back to sign in' })] }));
    return;
  }
  const host = h('div', {});
  const showConfirm = () => {
    const fields = {
      token: field('token', 'Reset code', { autocomplete: 'one-time-code', maxLength: 512 }),
      password: field('password', 'New password', { type: 'password', autocomplete: 'new-password', hint: `${settings.passwordMin} to ${settings.passwordMax} characters.`, maxLength: settings.passwordMax }),
      confirm: field('confirm', 'Repeat the new password', { type: 'password', autocomplete: 'new-password', maxLength: settings.passwordMax }),
    };
    clear(host);
    appendNodes(host, h('p', { class: 'muted', text: 'Enter the code you received and choose a new password. The code works once and expires.' }), form({
      id: 'reset-confirm-form',
      fields,
      submitLabel: 'Set new password',
      busyLabel: 'Saving…',
      validate: (v) => (!v.token.trim() ? { field: 'token', message: 'Enter the reset code.' } : passwordProblem('password', v.password) || (v.confirm !== v.password ? { field: 'confirm', message: 'The two passwords do not match.' } : null)),
      onSubmit: async (v) => {
        await confirmPasswordReset(v.token.trim(), v.password);
        clear(host);
        appendNodes(host, h('div', { class: 'state-box state-success', id: 'reset-success', role: 'status', tabindex: '-1' }, h('h3', { 'aria-level': '2', text: 'Password changed' }), h('p', { text: 'Sign in with your new password.' }), h('div', { class: 'state-actions' }, h('a', { class: 'btn btn-primary', href: '#/login', text: 'Sign in' }))));
        host.querySelector('#reset-success').focus();
      },
    }));
    host.querySelector('#token').focus();
  };
  const fields = { email: field('email', 'Email', { type: 'email', autocomplete: 'username', maxLength: 320 }) };
  appendNodes(host, form({
    id: 'reset-request-form',
    fields,
    submitLabel: 'Send reset code',
    busyLabel: 'Sending…',
    validate: (v) => emailProblem(v.email),
    onSubmit: async (v) => {
      await requestPasswordReset(v.email.trim());
      showConfirm();
    },
  }), h('p', { class: 'small' }, h('a', { href: '#', id: 'have-code', text: 'I already have a code', onClick: (event) => { event.preventDefault(); showConfirm(); } })));
  appendNodes(container, h('section', { class: 'panel auth-panel' }, host, h('p', { class: 'small auth-links' }, h('a', { href: '#/login', text: 'Back to sign in' }))));
}

export async function signOut() {
  try {
    await logout();
  } catch {
    /* the token may already be invalid; the local session ends either way */
  }
  endSession('signed-out');
}

export function renderAccount(container) {
  clear(container);
  appendNodes(container, h('h1', { class: 'view-title', text: 'Account' }));
  const user = currentUser();
  if (!user) {
    appendNodes(container, stateBox({ kind: 'empty', title: 'You are not signed in', actions: [h('a', { class: 'btn btn-primary', href: '#/login', text: 'Sign in' })] }));
    return;
  }
  const settings = getAuthSettings();
  const fields = {
    current_password: field('current_password', 'Current password', { type: 'password', autocomplete: 'current-password', maxLength: 512 }),
    new_password: field('new_password', 'New password', { type: 'password', autocomplete: 'new-password', hint: `${settings.passwordMin} to ${settings.passwordMax} characters.`, maxLength: settings.passwordMax }),
    confirm: field('confirm', 'Repeat the new password', { type: 'password', autocomplete: 'new-password', maxLength: settings.passwordMax }),
  };
  const done = h('p', { id: 'password-done', class: 'notice notice-success', role: 'status', tabindex: '-1', hidden: true });
  const f = form({
    id: 'password-form',
    fields,
    submitLabel: 'Change password',
    busyLabel: 'Saving…',
    validate: (v) => (!v.current_password ? { field: 'current_password', message: 'Enter your current password.' } : passwordProblem('new_password', v.new_password) || (v.confirm !== v.new_password ? { field: 'confirm', message: 'The two passwords do not match.' } : null)),
    onSubmit: async (v, el) => {
      await changePassword(v.current_password, v.new_password);
      el.reset();
      done.textContent = 'Password changed. Your other sign-ins were ended.';
      done.hidden = false;
      done.focus();
    },
  });
  appendNodes(
    container,
    h('section', { class: 'panel' }, h('h2', { text: 'Signed in' }), h('p', {}, h('span', { id: 'account-email', text: displayName(user.email) }), ' · ', h('span', { class: 'badge', id: 'account-role', text: user.role === 'admin' ? 'Administrator' : 'User' })),
      h('div', { class: 'state-actions' }, button('Sign out', { id: 'signout-btn', onClick: signOut }))),
    h('section', { class: 'panel' }, h('h2', { text: 'Change password' }), done, f),
  );
}
