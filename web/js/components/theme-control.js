// Theme choice control (System / Light / Dark) for the Settings dialog.  Owner: ATLAS.  Contract: web/css/INTEGRATION.md, section 5.
//
// Presentational: it renders three native radio inputs and talks only to js/theme.js.  It does not touch routing,
// application state, the backend, or the Save button: choosing an option applies at once (and is remembered).
//
// Usage (NEXUS, in openSettings()):
//   const theme = themeControl();
//   body.append(theme.element);          // above "Data source"
//   ...and when the dialog closes:       theme.destroy();
//
// Native radios give arrow-key navigation and screen-reader grouping for free.  Hooks: #cfg-theme (group),
// #cfg-theme-system / -light / -dark (inputs).

import { h } from '../ui.js';
import { getThemePreference, onThemeChange, setThemePreference } from '../theme.js';

const OPTIONS = [
  { value: 'system', label: 'System' },
  { value: 'light', label: 'Light' },
  { value: 'dark', label: 'Dark' },
];

/** @returns {{ element: HTMLElement, destroy: () => void }} */
export function themeControl() {
  const inputs = OPTIONS.map(({ value }) =>
    h('input', {
      type: 'radio',
      name: 'cfg-theme-choice',
      id: `cfg-theme-${value}`,
      value,
      onChange: (event) => {
        if (event.target.checked) setThemePreference(value);
      },
    }),
  );

  const sync = (preference) => {
    for (const input of inputs) input.checked = input.value === preference;
  };
  sync(getThemePreference());

  const group = h(
    'div',
    { class: 'segmented', id: 'cfg-theme', role: 'radiogroup', 'aria-labelledby': 'cfg-theme-label' },
    OPTIONS.map(({ value, label }, i) => h('label', { class: 'segmented-option' }, inputs[i], h('span', { text: label }))),
  );

  const element = h(
    'div',
    { class: 'form-field' },
    h('span', { class: 'form-field-label', id: 'cfg-theme-label', text: 'Theme' }),
    group,
    h('p', { class: 'form-field-help', text: 'System follows your device setting.' }),
  );

  // Another tab (or the OS, while "System" is chosen) can change the preference while the dialog is open.
  const destroy = onThemeChange(({ preference }) => sync(preference));
  return { element, destroy };
}
