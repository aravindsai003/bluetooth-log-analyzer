// Sign-in session and account settings (docs/api-contract.md section 3.7).
//
// The token is a credential: it lives in memory and in sessionStorage (gone when the tab closes),
// is never put in a URL, never logged, and is only ever sent to the API origin it came from.
// Nothing here talks to the network; api.js reads the token and reports 401s.

import { getConfig } from './config.js';

const KEY = 'bla.session';
const TOKEN_RE = /^[A-Za-z0-9_-]{16,256}$/;

let session = null; // { token, apiOrigin, expiresAt (ms), user: {userId, email, role} }
let loaded = false;
let generation = 0; // changes on every sign-in and sign-out
const listeners = new Set();

function validUser(u) {
  return u && typeof u.userId === 'string' && typeof u.email === 'string' && (u.role === 'user' || u.role === 'admin');
}

function restore() {
  if (loaded) return;
  loaded = true;
  try {
    const raw = globalThis.sessionStorage?.getItem(KEY);
    if (!raw) return;
    const s = JSON.parse(raw);
    if (s && TOKEN_RE.test(s.token) && typeof s.apiOrigin === 'string' && Number.isFinite(s.expiresAt) && s.expiresAt > Date.now() && validUser(s.user)) {
      session = { token: s.token, apiOrigin: s.apiOrigin, expiresAt: s.expiresAt, user: { userId: s.user.userId, email: s.user.email, role: s.user.role } };
    } else {
      globalThis.sessionStorage?.removeItem(KEY);
    }
  } catch {
    /* storage unavailable or corrupt: signed out */
  }
}

function persist() {
  try {
    if (session) globalThis.sessionStorage?.setItem(KEY, JSON.stringify(session));
    else globalThis.sessionStorage?.removeItem(KEY);
  } catch {
    /* in memory only */
  }
}

function emit(reason) {
  for (const fn of listeners) fn(session, reason);
}

/**
 * Which sign-in the page is in. An async job that starts under one value and finishes under another
 * belongs to someone else and must discard its result (an upload answered after sign-out, say).
 */
export function sessionGeneration() {
  return generation;
}

export function onSessionChange(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

/** The signed-in user ({userId, email, role}) or null. An expired session counts as signed out. */
export function currentUser() {
  restore();
  if (session && session.expiresAt <= Date.now()) {
    session = null;
    persist();
  }
  return session ? session.user : null;
}

/** The token, only for the API origin it was issued by; null otherwise. */
export function tokenFor(apiOrigin) {
  restore();
  if (!currentUser() || session.apiOrigin !== apiOrigin) return null;
  return session.token;
}

/** Keep a session from a validated login response (see api.js login()). */
export function startSession({ token, expiresAt, user }, apiOrigin) {
  session = { token, apiOrigin, expiresAt, user };
  loaded = true;
  generation += 1;
  persist();
  emit('signed-in');
}

/** Replace the stored user (the backend is the authority on the role). Returns true when something changed. */
export function updateUser(user) {
  restore();
  if (!session || !validUser(user)) return false;
  const changed = session.user.role !== user.role || session.user.email !== user.email || session.user.userId !== user.userId;
  session = { ...session, user: { userId: user.userId, email: user.email, role: user.role } };
  persist();
  return changed;
}

/** reason: 'signed-out' | 'expired' | 'settings'. Safe to call when already signed out. */
export function endSession(reason = 'signed-out') {
  restore();
  const had = session !== null;
  session = null;
  persist();
  if (had) {
    generation += 1;
    emit(reason);
  }
}

// ---- Account settings reported by GET /api/auth/config -------------------------------------------------

const DEFAULT_AUTH = Object.freeze({ known: false, mode: 'off', registration: 'closed', passwordMin: 10, passwordMax: 128, resetAvailable: false });
let authSettings = { ...DEFAULT_AUTH };

export function getAuthSettings() {
  return authSettings;
}

export function setAuthSettings(next) {
  authSettings = { ...DEFAULT_AUTH, ...next, known: true };
}

/** Accounts are in use: Live mode and the backend reported auth_mode "required". */
export function accountsRequired() {
  return getConfig().mode === 'live' && authSettings.mode === 'required';
}

export function resetAuthSettings() {
  authSettings = { ...DEFAULT_AUTH };
}

/** Test hook. */
export function _resetSessionForTests() {
  session = null;
  loaded = false;
  listeners.clear();
  authSettings = { ...DEFAULT_AUTH };
}
