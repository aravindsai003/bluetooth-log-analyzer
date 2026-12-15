// Helpers for text that comes from outside this page: file names the user picks,
// names and messages the backend sends back. Rendering is always textContent;
// these helpers additionally keep such text readable and honest on screen
// (no hidden control or direction-switching characters, bounded length) and
// decide which names may be offered to the browser as a download name.

// C0/C1 controls, bidirectional overrides/isolates and marks, zero-width characters,
// line/paragraph separators and the BOM. Any of these can reorder or hide text.
const INVISIBLE_RE = /[\u0000-\u001f\u007f-\u009f\u00ad\u061c\u180e\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff\ufff9-\ufffb]/g;

/**
 * A file name (or any short label) made safe to show: invisible and
 * direction-changing characters are dropped, whitespace is collapsed, and long
 * names are shortened in the middle so the extension stays visible.
 */
export function displayName(raw, { max = 120, fallback = '(unnamed file)' } = {}) {
  let text = String(raw ?? '').replace(INVISIBLE_RE, ' ').replace(/\s+/g, ' ').trim();
  if (!text) return fallback;
  if (text.length > max) {
    const keep = Math.max(8, max - 1);
    const tail = Math.min(12, Math.floor(keep / 3));
    text = `${text.slice(0, keep - tail)}…${text.slice(text.length - tail)}`;
  }
  return text;
}

/** An error message from the backend, bounded and stripped of invisible characters. */
export function messageText(raw, max = 300) {
  const text = String(raw ?? '').replace(INVISIBLE_RE, ' ').replace(/\s+/g, ' ').trim();
  return text.length > max ? `${text.slice(0, max - 1)}…` : text;
}

const DOWNLOAD_NAME_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$/;

/**
 * Whether `name` may be passed to the browser as a download file name:
 * ASCII letters, digits, dot, underscore, hyphen; starts with a letter or digit
 * (no hidden files, no "." or ".."), at most 100 characters, no "..".
 */
export function isSafeDownloadName(name) {
  return typeof name === 'string' && DOWNLOAD_NAME_RE.test(name) && !name.includes('..');
}

/** `name` when it is a safe download name, else null. */
export function safeDownloadName(name) {
  return isSafeDownloadName(name) ? name : null;
}
