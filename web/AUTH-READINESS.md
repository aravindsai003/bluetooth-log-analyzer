# Auth and admin readiness (frontend, by NEXUS)

Status: **no auth or admin API exists.** `docs/api-contract.md` v1.0 states there is
no authentication and that history is global (around lines 818, 883-894). No login,
register, reset, role, session or admin endpoint is documented, so no such screen is
built. This file lists where the frontend will change once TITAN publishes a contract.
It is a plan, not a feature.

## Contract needed from TITAN (nothing is assumed)
1. Session mechanism: cookie or bearer token. Decides CORS credentials, CSP and storage.
2. Endpoints and exact request/response fields: register, login, logout, password
   reset request and confirm, current user (`me`).
3. Error codes for unauthenticated (401?) and forbidden-by-role (403) and their
   `details`. The existing 403 `forbidden` already means Host/Origin refusal
   (`details.reason` host|origin), so the two must be distinguishable.
4. Role field name and values; admin endpoints; user-scoped history semantics
   (does `GET /api/results` filter by user; what happens to existing global rows).
5. Rate-limit or lockout responses (status, `Retry-After`).

## Where the frontend changes
| Concern | File | Current state | Change when contract exists |
|---|---|---|---|
| Sole network layer | `js/api.js` `request()` line 44 | no credentials, `redirect:'error'` | credentials/Authorization header in one place; map 401 to a sign-in state |
| Auth state | new `js/session.js` | none | in memory first; no token in localStorage unless TITAN requires it |
| Routes and guards | `js/app.js` `ROUTES` line 17, `renderView()` line 52 | no guards | add `login`, `register`, `reset`, `admin` routes; role check hides nav and blocks render |
| Header | `js/app.js` | mode/API badges only | user menu, sign out |
| History | `js/history.js` | global list, delete for everyone | scoped list; clear on sign-out |
| Last analysis | `js/state.js` line 8 `bla.lastAnalysis` | sessionStorage id | clear on sign-out/user change |
| Settings | `js/app.js` `openSettings()` | mode, API address | unchanged; remote API warning must mention sending credentials |
| Errors | `js/ui.js` `CODE_TITLES`, `describeError` | no 401 | add 401 text; keep 403 host/origin text |
| CSP | `index.html` line 11 | `connect-src` allows local and https | check if credentialed cross-origin needs change |
| Tests | `tests/e2e/run_e2e.py` | no auth | simulated auth first, real-backend only when it exists |

## Rules kept
- Admin UI is built only against a real authenticated admin API, never mock admin data.
- Passwords are never stored, logged, put in URLs, or shown in errors.
- Role checks in the UI are convenience only; the backend must enforce them.
