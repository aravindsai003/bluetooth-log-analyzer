# Manual QA checklist (for a person, not a script)

The automated suites (`web/tests/unit`, `web/tests/e2e/run_e2e.py`) drive Chromium only. They cannot judge how the page
*feels* with a keyboard, a screen reader, a real phone, or other browsers. This list is what is still left for a human.
Nothing here has been done by automation, and nobody should tick a box without doing the step.

**How to use it:** copy this file, fill in *Tester / Date / Browser + version / OS / Device / Backend (mock or live, commit)*,
tick each item or write what went wrong (with the page, theme and steps). Run the whole list once in **dark** (the default)
and once in **light**; items marked **(both)** need both themes.

Setup: mock mode needs no backend: open `web/index.html` through any static server (`python3 -m http.server -d web 8080`,
then `http://127.0.0.1:8080/?mode=mock`). For the account pages start the backend with accounts on, for example
`BTLA_AUTH_MODE=required BTLA_REGISTRATION=open python -m src.web` after `python -m src.auth --password-stdin create-admin <email>`.

---

## 1. Keyboard only (unplug or ignore the mouse) **(both)**

- [ ] Tab from the address bar: the first stop is **Skip to content**; Enter jumps past the navigation.
- [ ] Every control can be reached and used with Tab / Shift+Tab / Enter / Space / arrow keys. Nothing needs a mouse. Nothing traps focus.
- [ ] The Tab order follows the visual order on every page (Dashboard, Upload, History, Log entries, Diagnostics, Statistics, Reports, Account, Admin, sign-in, register).
- [ ] Phone width or a narrow window: **Menu** opens the navigation, Tab stays inside it while open, **Esc** closes it, focus returns to the Menu button.
- [ ] **Settings** dialog: opens with Enter, focus moves inside, Tab stays inside, **Esc** closes, focus returns to the Settings button.
- [ ] Theme control: arrow keys move between System / Light / Dark and the page changes immediately.
- [ ] Upload: the drop zone can be activated from the keyboard to open the file chooser; after choosing a file focus is somewhere sensible.
- [ ] After an upload finishes or fails, focus lands on the result message or **Try again**, not on the page top.
- [ ] Results table: sorting, filtering, search, **Show more** and **Clear filters** keep focus on (or next to) what you pressed.
- [ ] History: paging, **Delete** (and its confirmation), **Download report**: focus is never lost to the top of the page.

## 2. Visible focus **(both)**

- [ ] Every focused control shows a clearly visible ring/outline, against both the dark and the light background.
- [ ] The ring is visible on buttons, links, inputs, radio buttons, table sort buttons, dialog buttons and the Menu button.
- [ ] Windows **forced colours / High Contrast** mode (or `forced-colors` emulation in DevTools): text is readable, focus is still visible, nothing disappears.
- [ ] Browser zoom 200 % and 400 % (and text-only zoom): no text is cut off, no content is lost, no sideways scrolling for ordinary reading (wide tables may scroll inside their own box).
- [ ] `prefers-reduced-motion` on (OS setting): no distracting animation.

## 3. Screen reader walkthrough

Use at least one: **NVDA + Firefox or Chrome** (Windows), **VoiceOver + Safari** (macOS/iOS), **TalkBack + Chrome** (Android). Say which in your notes.

- [ ] Page title and the main heading are announced on each page; headings form a sensible outline (no skipped or duplicate levels that confuse).
- [ ] Landmarks: banner, navigation, main, the notices region. The current page in the navigation is announced as current.
- [ ] Form fields (sign-in, register, account, upload filters) have spoken labels; required/invalid state and the error text are announced; focus goes to the error summary or the field.
- [ ] Status messages are announced without moving focus (upload progress, "sign-in ended" notice, success messages). Errors are announced as alerts.
- [ ] The severity badges (Error / Warning / Info) are understandable without colour.
- [ ] Tables: column headers are announced when moving between cells; the **History** table on a phone (stacked layout) still reads sensibly.
- [ ] **Charts** (Statistics): the chart has a text alternative or an accompanying table/summary; you can learn the numbers without seeing the picture. Note what you actually hear.
- [ ] Dialogs (Settings, confirmations): announced as dialogs with a title; background content is not read while open.
- [ ] The theme control is announced as a group with three options and says which is selected.

## 4. Authentication flows (live backend with accounts)

- [ ] Register (if open): weak password refused with an understandable message; duplicate email refused; success signs you in.
- [ ] Sign in with a wrong password: one clear message; nothing reveals whether the email exists.
- [ ] Five wrong passwords: the account locks for a while (backend) and the message is understandable.
- [ ] Many rapid sign-in attempts: the **Too many attempts** message shows with a wait time; the form works again afterwards.
- [ ] Sign out, then use the browser **Back** button: no previous person's data is visible; you land on sign-in.
- [ ] Two accounts in turn in the same tab (A signs out, B signs in): B sees only B's History and results; nothing of A's flashes by. Also try signing out **during** an upload and **during** a History refresh.
- [ ] Leave a tab open until the session expires (or sign out from a second tab): the next action sends you to sign-in with "Your sign-in ended".
- [ ] Change your password: other sessions are signed out; the old password stops working.
- [ ] Password reset: request for a real address and for an unknown address look the same on screen; the email arrives (with SMTP configured); the code works once.
- [ ] Administrator pages: the user list loads; create, disable, make admin, delete work; the **last administrator** cannot be removed or demoted. A normal user cannot reach `#/admin` (no menu item, no page).
- [ ] Insecure address: open the app over plain `http://` on a non-local address: the warning about sending a password/token unprotected is shown.

## 5. Theme switching (both)

- [ ] First visit with no saved choice: the page is **dark**, whatever the OS theme is.
- [ ] Settings → Light: the whole page changes at once, no flash of dark; reload: still light; open another page: still light.
- [ ] Settings → System: follows the OS (change the OS theme while the page is open: it follows live). Back to Dark: stays dark.
- [ ] Reload with Light saved on a slow connection (DevTools: throttle to Slow 3G): no white/dark flash before the right theme appears.
- [ ] Every page in light: text is readable, borders and inputs are visible, badges and notices are distinguishable, nothing is "invisible text on a similar background".
- [ ] Statistics charts change colours with the theme and stay readable; legends and gridlines are visible.

## 6. Real phone / tablet (not just a narrow desktop window)

- [ ] At least one real iPhone/iPad (Safari) and one real Android phone (Chrome). Note model and OS version.
- [ ] Portrait and landscape: nothing is cut off, no sideways page scroll (except tables inside their own scroll box).
- [ ] Tap targets are comfortable (no mis-taps on links, buttons, the Menu button, sort buttons, pager).
- [ ] The on-screen keyboard does not hide the field you are typing in; sign-in and register are usable.
- [ ] Upload: the file picker opens, a log from the phone can be chosen and analysed.
- [ ] Known issue (automation found it, not yet fixed): at **360 px wide** the "MACs masked" badge pushes **Log entries**, **Diagnostics** and **Reports** about 12 px wider than the screen. Confirm on a real small phone and note whether it is noticeable.

## 7. Chart readability (both)

- [ ] Statistics page: severity, category and timeline charts are understandable at a glance; colours are distinguishable (also with a colour-blindness simulator in DevTools: protanopia, deuteranopia, tritanopia).
- [ ] Labels and numbers are not clipped or overlapping on a phone; tooltips are usable by touch.
- [ ] With very few entries and with many categories: still readable, no empty or broken chart.
- [ ] Switching theme while on the Statistics page redraws the charts correctly.

## 8. UI kit page

- [ ] Open `web/css/kit/index.html` (served from the same static server). Every component is displayed; none is broken or unstyled.
- [ ] Check it in dark and light, at desktop and phone width, with the keyboard (focus visible, sensible Tab order).
- [ ] The kit page is a development aid: confirm it is **not** linked from the application and decide whether it should ship with a deployment.

## 9. Upload and error recovery

- [ ] Drag and drop a log; choose a log with the button; choose an empty file, a file over the size limit and a non-text file: each gives a clear message and does not break the page.
- [ ] After a failed upload the chosen file stays selected and **Try again** sends the same file.
- [ ] Stop the backend during an upload: a clear "backend unreachable" style message, no broken page; start it again and **Try again** works.
- [ ] Backend busy (503): message with a wait time; retry works.
- [ ] While uploads are refused, **History** and **Log entries** still show earlier analyses.
- [ ] (When TITAN's storage protection exists) storage-full / quota refusals show the backend's own message; nothing else changes. *Not testable yet: the contract has no storage-full response.*
- [ ] Delete an analysis from History, then try to open its report: a clear "expired/not found" message, not a blank page.
- [ ] Download a report: the file opens and contains what the page showed.

## 10. Administrator interface (live, as administrator)

- [ ] User table readable on desktop and phone; buttons have clear names; destructive actions ask for confirmation.
- [ ] Metrics page shows counts only (no emails, file names or log text).
- [ ] After signing out and signing in as a normal user nothing of the admin pages remains on screen or reachable.

## 11. Browser console and CSP

- [ ] Open DevTools → Console on every page, in both themes, while doing the flows above: **no errors and no warnings** (a single 401 line after a deliberately wrong password is expected).
- [ ] No "Content Security Policy" violation messages; nothing blocked.
- [ ] Network tab: no request leaves for a host other than this page and the configured API; no third-party fonts, scripts or analytics.
- [ ] The Authorization token never appears in a URL or in the console.
- [ ] Repeat the main flows (sign in, upload, History, Statistics, theme change) in **Firefox** and **Safari** as well as Chrome/Edge; note anything that differs (the automated tests use Chromium only).

## 12. Sign-off

| Area | Done by | Date | Result (pass / issues, link to notes) |
|---|---|---|---|
| Keyboard | | | |
| Focus + zoom + forced colours | | | |
| Screen reader (which?) | | | |
| Auth flows | | | |
| Theme switching | | | |
| Real phone(s) (which?) | | | |
| Charts | | | |
| UI kit | | | |
| Upload / recovery | | | |
| Admin | | | |
| Console / CSP / other browsers | | | |
