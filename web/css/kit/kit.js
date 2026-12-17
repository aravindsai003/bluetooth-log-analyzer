// UI kit page script (design preview only; not part of the application). External module: CSP-safe.
import { initTheme } from '../../js/theme.js';
import { themeControl } from '../../js/components/theme-control.js';

initTheme();
document.querySelector('#theme-slot').append(themeControl().element);

const swatchVars = ['--bg', '--surface', '--surface-2', '--surface-3', '--border', '--border-strong', '--border-control', '--text', '--text-dim', '--text-faint',
  '--accent', '--accent-hover', '--error', '--warning', '--info', '--ok', '--issue', '--mock-bg', '--chart-1', '--chart-2', '--chart-3', '--chart-4', '--chart-5', '--chart-6'];
const sw = document.querySelector('#swatches');
for (const name of swatchVars) {
  const box = document.createElement('div'); box.className = 'sw';
  const chip = document.createElement('div'); chip.className = 'sw-chip'; chip.style.background = `var(${name})`; // CSSOM write: allowed under style-src 'self'
  const label = document.createElement('div'); label.className = 'sw-name'; label.textContent = name;
  box.append(chip, label); sw.append(box);
}
const spacing = document.querySelector('#spacing');
[1, 2, 3, 4, 5, 6, 7, 8].forEach((n) => { const s = document.createElement('span'); s.style.height = `var(--space-${n})`; s.title = `--space-${n}`; spacing.append(s); });
const radii = document.querySelector('#radii');
for (const n of ['sm', 'md', 'lg', 'xl', 'full']) { const s = document.createElement('span'); s.style.borderRadius = `var(--radius-${n})`; s.textContent = `--radius-${n}`; radii.append(s); }
const otp = document.querySelector('#otp');
for (let i = 1; i <= 6; i += 1) { const c = document.createElement('input'); c.className = 'input'; c.maxLength = 1; c.inputMode = 'numeric'; c.autocomplete = 'one-time-code'; c.setAttribute('aria-label', `Digit ${i}`); otp.append(c); }
const pw = document.querySelector('#k-pw'); const toggle = document.querySelector('#k-pw-toggle');
toggle.addEventListener('click', () => { const show = pw.type === 'password'; pw.type = show ? 'text' : 'password'; toggle.textContent = show ? 'Hide' : 'Show'; });
const dlg = document.querySelector('#kit-dialog');
document.querySelector('#open-dialog').addEventListener('click', () => dlg.showModal());
document.querySelector('#close-dialog').addEventListener('click', () => dlg.close());
