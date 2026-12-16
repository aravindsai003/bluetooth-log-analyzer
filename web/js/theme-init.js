/* Theme pre-paint script.  Owner: ATLAS.  Contract: web/css/README.md ("Theme contract").

   A CLASSIC (non-module) script, loaded synchronously from <head> BEFORE the stylesheet, so html[data-theme] is
   set before the first paint and a visitor who chose light (or whose OS is light, with "system") never sees a
   dark flash.  It is an external file, not inline, so it runs under a strict Content-Security-Policy
   (script-src 'self').

   It repeats the three lines of resolution logic in js/theme.js because a classic script cannot import a module.
   web/tests/unit/theme.test.mjs runs both against every combination and fails if they ever disagree.
   Keep it tiny; anything beyond "decide and set the attribute" belongs in theme.js. */
(function () {
  var preference = 'dark'; // = DEFAULT_PREFERENCE in theme.js
  var theme = 'dark';
  try {
    var stored = window.localStorage.getItem('bla.theme');
    if (stored === 'system' || stored === 'light' || stored === 'dark') preference = stored;
    theme = preference === 'system' ? (window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark') : preference;
  } catch (e) {
    /* storage or matchMedia unavailable: keep the dark baseline */
  }
  var root = document.documentElement;
  root.setAttribute('data-theme', theme);
  root.setAttribute('data-theme-preference', preference);
  var meta = document.querySelector('meta[name="color-scheme"]');
  if (meta) meta.setAttribute('content', theme);
})();
