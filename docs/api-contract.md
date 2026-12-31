# Bluetooth Log Analyzer: API contract

**Version 1.0** · Audience: the web application developer (PLANY) · Owner: the backend

This document is the single source of truth for the HTTP API that the web
application calls. All JSON examples below are **real output of the analysis
engine** on `sample_logs/dmesg_sample.log` (only the analysis ID and creation
time are fixed placeholder values). A test fails if this document and the code
disagree.

> **Status:** v1.0 is the proposed contract, **aligned with the frontend's own
> proposal** (`web/API_CONTRACT.md`): the result object is flat and its core
> fields are the same ones the CLI prints with `--format json`. Please confirm
> it, or list changes you need, **before** building against it. After
> confirmation, changes follow the [change policy](#10-change-policy). Nothing
> changes silently.

## Contents

1. [How the web app uses the API](#1-how-the-web-app-uses-the-api)
2. [Conventions](#2-conventions)
3. [Endpoints](#3-endpoints)
4. [The analysis result object](#4-the-analysis-result-object)
5. [Errors](#5-errors)
6. [Validation rules and upload restrictions](#6-validation-rules-and-upload-restrictions)
7. [CORS](#7-cors)
8. [Retention, privacy and security](#8-retention-privacy-and-security)
9. [Running the backend locally](#9-running-the-backend-locally)
10. [Change policy](#10-change-policy)
11. [Open items to confirm](#11-open-items-to-confirm)

## 1. How the web app uses the API

1. `GET /api/health` on start-up: confirms the backend is reachable and returns
   the **upload limits**, so the page can reject a too-large file before sending it.
2. `POST /api/analyze` with the log file: returns the **complete analysis result**
   in the response, so no second request is needed to show it.
3. Show the result. A "Download report" button links to `result.report.url`.
4. `GET /api/results/{analysis_id}` re-fetches a result later (for example after
   a page reload, while the result is still retained, see [section 8](#8-retention-privacy-and-security)).
5. `GET /api/results` lists the stored analyses (a history page) and
   `DELETE /api/results/{analysis_id}` removes one.

## 2. Conventions

- **Format:** requests that carry data are `multipart/form-data`; every other
  response is `application/json` (UTF-8), except the report download.
- **Base URL:** configurable (for example `http://localhost:8000`). All paths
  here start with `/api`. URLs inside responses (such as `report.url`) are
  **relative to the base URL**.
- **Analysis ID:** 32 lowercase hexadecimal characters.
- **`generated_at`:** ISO 8601, UTC, always `YYYY-MM-DDTHH:MM:SSZ`.
- **Severity values:** exactly `ERROR`, `WARNING` or `INFO` (uppercase).
- **Log timestamps** (`timestamp` inside entries and `time_span`) are **strings
  exactly as they appear in the log, not normalised**. Depending on the log they
  look like `12.883301` (seconds since boot), `Dec 09 06:42:10` (no year or time
  zone) or `2025-12-10T01:20:00+0000`. Display them as text; do not parse them.
  `generated_at` is the only timestamp guaranteed to be ISO 8601.
- **Nullable fields** are documented as `string | null`; they are always present,
  never omitted.
- **Unknown fields:** clients must ignore fields they do not know, so additive
  changes stay compatible (see the change policy).
- **Ordering:** `findings` follow the order of the detection rules, not time or
  severity, so sort client-side if you need another order. Keys of `sources`
  are ordered most frequent first but should be treated as an unordered map.

## 3. Endpoints

| Method | Path | Purpose | Success |
|---|---|---|---|
| GET | `/api/health` | Liveness and limits | 200 |
| POST | `/api/analyze` | Upload and analyze a log | 201 |
| GET | `/api/results` | List stored analyses, newest first | 200 |
| GET | `/api/results/{analysis_id}` | Fetch a stored result | 200 |
| GET | `/api/results/{analysis_id}/report` | Download the Markdown report | 200 |
| DELETE | `/api/results/{analysis_id}` | Delete an analysis, its findings and its report | 204 |

### 3.1 `GET /api/health`

No parameters. Returns `200`:

<!-- example:health -->
```json
{
  "status": "ok",
  "version": "1.0",
  "rule_count": 24,
  "limits": {
    "max_upload_bytes": 5242880,
    "max_line_length": 4096,
    "max_result_entries": 2000,
    "max_stored_results": 100,
    "result_ttl_seconds": 3600
  }
}
```

| Field | Type | Meaning |
|---|---|---|
| `status` | string | Always `"ok"` when the backend answers |
| `version` | string | Contract version (this document) |
| `rule_count` | integer | Number of active detection rules |
| `limits` | object | The backend's current limits (fields below) |
| `limits.max_upload_bytes` | integer | Largest accepted upload, in bytes |
| `limits.max_line_length` | integer | Longer lines are truncated (with a warning) |
| `limits.max_result_entries` | integer | Most log entries returned in `entries` |
| `limits.max_stored_results` | integer | Results kept at once; the oldest are dropped |
| `limits.result_ttl_seconds` | integer | How long a result stays available |

### 3.2 `POST /api/analyze`

Uploads one log file and analyzes it synchronously.

**Request:** `Content-Type: multipart/form-data` with a **file field named
`file`** and, optionally, a text field `redact`. Other parts are ignored.

| Field | Required | Meaning |
|---|---|---|
| `file` | yes | The log file |
| `redact` | no | `"true"` (default) masks MAC addresses as `<MAC>` in every text value; `"false"` keeps them. An empty or absent field means the default (`"true"`). Any other value is `400 invalid_request` with `details.field` = `"redact"`. The result's `redacted` field says what was done |

```bash
curl -F "file=@sample_logs/dmesg_sample.log" http://localhost:8000/api/analyze
```

```javascript
const form = new FormData();
form.append("file", fileInput.files[0]);   // field name must be "file"
form.append("redact", "true");             // optional; "true" is the default
const response = await fetch(`${API_BASE}/api/analyze`, { method: "POST", body: form });
// Do NOT set the Content-Type header yourself; the browser adds the boundary.
```

**Success: `201 Created`.** Headers: `Location: /api/results/{analysis_id}`.
Body: the [analysis result object](#4-the-analysis-result-object):

<!-- example:analyze-response -->
```json
{
  "schema_version": "1.0",
  "analysis_id": "0123456789abcdef0123456789abcdef",
  "generated_at": "2026-12-11T05:30:00Z",
  "redacted": true,
  "source": "dmesg_sample.log",
  "upload": {
    "size_bytes": 758,
    "unrecognised_lines": 0,
    "truncated_lines": 0
  },
  "total_entries": 12,
  "time_span": {
    "first": "3.512345",
    "last": "25.000001"
  },
  "kernel_version": null,
  "severity_counts": {
    "ERROR": 3,
    "WARNING": 2,
    "INFO": 7
  },
  "sources": {
    "Bluetooth": 11,
    "NET": 1
  },
  "finding_count": 4,
  "top_problems": [
    {
      "message": "hci0: Direct firmware load for intel/ibt-<N>-<N>-<N>.sfi failed with error -<N>",
      "severity": "ERROR",
      "count": 1
    },
    {
      "message": "hci0: Opcode <HEX> failed: -<N>",
      "severity": "ERROR",
      "count": 1
    },
    {
      "message": "hci0: Retrying controller reset",
      "severity": "WARNING",
      "count": 1
    },
    {
      "message": "hci0: Warning: firmware version is older than expected",
      "severity": "WARNING",
      "count": 1
    },
    {
      "message": "hci0: command <HEX> tx timeout",
      "severity": "ERROR",
      "count": 1
    }
  ],
  "findings": [
    {
      "rule": "hci_command_timeout",
      "title": "HCI command timeout",
      "category": "hci",
      "severity": "ERROR",
      "count": 1,
      "advice": "The controller stopped answering HCI commands. Check the adapter firmware and USB power management (try a different port, 'usbcore.autosuspend=-1'), then reload the driver.",
      "first_seen": {
        "timestamp": "12.883301",
        "source": "Bluetooth",
        "message": "hci0: command 0x0c03 tx timeout"
      },
      "last_seen": {
        "timestamp": "12.883301",
        "source": "Bluetooth",
        "message": "hci0: command 0x0c03 tx timeout"
      }
    },
    {
      "rule": "hci_opcode_failed",
      "title": "HCI opcode failed",
      "category": "hci",
      "severity": "ERROR",
      "count": 1,
      "advice": "A specific HCI command was rejected or timed out (-110 means timeout). Note the opcode and compare it with the Bluetooth specification and the vendor firmware notes.",
      "first_seen": {
        "timestamp": "14.901122",
        "source": "Bluetooth",
        "message": "hci0: Opcode 0x0c03 failed: -110"
      },
      "last_seen": {
        "timestamp": "14.901122",
        "source": "Bluetooth",
        "message": "hci0: Opcode 0x0c03 failed: -110"
      }
    },
    {
      "rule": "firmware_load_failure",
      "title": "Firmware load failure",
      "category": "firmware",
      "severity": "ERROR",
      "count": 1,
      "advice": "The kernel could not load adapter firmware. Install or update 'linux-firmware' and check the file named in the message exists under /lib/firmware.",
      "first_seen": {
        "timestamp": "4.220114",
        "source": "Bluetooth",
        "message": "hci0: Direct firmware load for intel/ibt-19-0-4.sfi failed with error -2"
      },
      "last_seen": {
        "timestamp": "4.220114",
        "source": "Bluetooth",
        "message": "hci0: Direct firmware load for intel/ibt-19-0-4.sfi failed with error -2"
      }
    },
    {
      "rule": "controller_reset",
      "title": "Controller reset or hardware error",
      "category": "controller",
      "severity": "WARNING",
      "count": 2,
      "advice": "The controller was reset or reported a hardware error. This is often recovery from an earlier failure: look at the entries just before it.",
      "first_seen": {
        "timestamp": "20.004455",
        "source": "Bluetooth",
        "message": "hci0: Retrying controller reset"
      },
      "last_seen": {
        "timestamp": "22.310987",
        "source": "Bluetooth",
        "message": "hci0: Controller reset complete"
      }
    }
  ],
  "first_errors": [
    {
      "timestamp": "4.220114",
      "source": "Bluetooth",
      "message": "hci0: Direct firmware load for intel/ibt-19-0-4.sfi failed with error -2"
    },
    {
      "timestamp": "12.883301",
      "source": "Bluetooth",
      "message": "hci0: command 0x0c03 tx timeout"
    },
    {
      "timestamp": "14.901122",
      "source": "Bluetooth",
      "message": "hci0: Opcode 0x0c03 failed: -110"
    }
  ],
  "warnings": [],
  "entries": [
    {
      "timestamp": "3.512345",
      "source": "Bluetooth",
      "message": "Core ver 2.22",
      "severity": "INFO",
      "rules": []
    },
    {
      "timestamp": "3.512367",
      "source": "NET",
      "message": "Registered PF_BLUETOOTH protocol family",
      "severity": "INFO",
      "rules": []
    },
    {
      "timestamp": "3.512369",
      "source": "Bluetooth",
      "message": "HCI device and connection manager initialized",
      "severity": "INFO",
      "rules": []
    },
    {
      "timestamp": "3.512377",
      "source": "Bluetooth",
      "message": "HCI socket layer initialized",
      "severity": "INFO",
      "rules": []
    },
    {
      "timestamp": "4.101820",
      "source": "Bluetooth",
      "message": "hci0: Bootloader revision 0.4 build 0 week 30 2018",
      "severity": "INFO",
      "rules": []
    },
    {
      "timestamp": "4.150002",
      "source": "Bluetooth",
      "message": "hci0: Warning: firmware version is older than expected",
      "severity": "WARNING",
      "rules": []
    },
    {
      "timestamp": "4.220114",
      "source": "Bluetooth",
      "message": "hci0: Direct firmware load for intel/ibt-19-0-4.sfi failed with error -2",
      "severity": "ERROR",
      "rules": [
        "firmware_load_failure"
      ]
    },
    {
      "timestamp": "12.883301",
      "source": "Bluetooth",
      "message": "hci0: command 0x0c03 tx timeout",
      "severity": "ERROR",
      "rules": [
        "hci_command_timeout"
      ]
    },
    {
      "timestamp": "14.901122",
      "source": "Bluetooth",
      "message": "hci0: Opcode 0x0c03 failed: -110",
      "severity": "ERROR",
      "rules": [
        "hci_opcode_failed"
      ]
    },
    {
      "timestamp": "20.004455",
      "source": "Bluetooth",
      "message": "hci0: Retrying controller reset",
      "severity": "WARNING",
      "rules": [
        "controller_reset"
      ]
    },
    {
      "timestamp": "22.310987",
      "source": "Bluetooth",
      "message": "hci0: Controller reset complete",
      "severity": "INFO",
      "rules": [
        "controller_reset"
      ]
    },
    {
      "timestamp": "25.000001",
      "source": "Bluetooth",
      "message": "MGMT ver 1.22",
      "severity": "INFO",
      "rules": []
    }
  ],
  "entries_total": 12,
  "entries_truncated": false,
  "report": {
    "available": true,
    "format": "markdown",
    "filename": "bluetooth-report-01234567.md",
    "url": "/api/results/0123456789abcdef0123456789abcdef/report"
  }
}
```

**Errors:** `400 missing_file`, `400 empty_file`, `400 invalid_request`,
`413 file_too_large`, `415 unsupported_file_content`, `500 internal_error`
(see [section 5](#5-errors)).

### 3.3 `GET /api/results/{analysis_id}`

Returns `200` with the same body as the `POST /api/analyze` response, or
`404 not_found` if the ID is unknown, malformed or the result has expired.
Both cases return the same `404`, by design.

### 3.4 `GET /api/results/{analysis_id}/report`

Returns the diagnostic report as **Markdown** (`200`):

- `Content-Type: text/markdown; charset=utf-8`
- `Content-Disposition: attachment; filename="bluetooth-report-<first 8 id characters>.md"`
  (the same file name is in `result.report.filename`)

Fetch it with a normal link (the browser downloads it), or with `fetch()` and
render the text yourself. Errors: `404 not_found`.

The report is generated when the analysis runs, with the same `redact` choice
as the result (see [section 8](#8-retention-privacy-and-security)).

### 3.5 `GET /api/results`

Lists the stored analyses, **newest first**. Use it for a history page.

Query parameters (both optional):

| Parameter | Default | Rule |
|---|---|---|
| `limit` | `50` | A whole number from 1 to 200 |
| `offset` | `0` | A whole number, 0 or more |

Anything else (a negative number, a decimal, text, an empty value) is
`400 invalid_request`, and `details.field` names the parameter:

<!-- example:error-invalid-limit -->
```json
{
  "error": {
    "code": "invalid_request",
    "message": "The 'limit' parameter must be a whole number from 1 to 200.",
    "details": {
      "field": "limit"
    }
  }
}
```

Returns `200`:

<!-- example:list-response -->
```json
{
  "items": [
    {
      "analysis_id": "0123456789abcdef0123456789abcdef",
      "source": "dmesg_sample.log",
      "generated_at": "2026-12-11T05:30:00Z",
      "expires_at": "2027-01-10T05:30:00Z",
      "redacted": true,
      "total_entries": 12,
      "severity_counts": {
        "ERROR": 3,
        "WARNING": 2,
        "INFO": 7
      },
      "finding_count": 4,
      "report": {
        "available": true,
        "filename": "bluetooth-report-01234567.md",
        "url": "/api/results/0123456789abcdef0123456789abcdef/report"
      }
    },
    {
      "analysis_id": "fedcba9876543210fedcba9876543210",
      "source": "journal_json_sample.log",
      "generated_at": "2026-12-10T03:30:00Z",
      "expires_at": "2027-01-09T03:30:00Z",
      "redacted": true,
      "total_entries": 7,
      "severity_counts": {
        "ERROR": 2,
        "WARNING": 1,
        "INFO": 4
      },
      "finding_count": 3,
      "report": {
        "available": true,
        "filename": "bluetooth-report-fedcba98.md",
        "url": "/api/results/fedcba9876543210fedcba9876543210/report"
      }
    }
  ],
  "total": 2,
  "limit": 50,
  "offset": 0
}
```

- `items`: one entry per analysis, newest first (an empty list when nothing is stored).
- `total`: how many analyses are stored in all, not just on this page. Use it
  to build page links: the number of pages is `ceil(total / limit)`.
- `limit` and `offset`: the values that were used.
- Each item has `analysis_id`; `source` (the file name, always masked);
  `generated_at`; `expires_at` (when the analysis will be removed
  automatically, ISO 8601 UTC, the same format as `generated_at`); `redacted`;
  `total_entries`; `severity_counts` (`ERROR`, `WARNING`, `INFO`);
  `finding_count`; and `report` (`available`, `filename`, `url`, the same
  values as in the full result). The item's `report` has exactly those three
  keys: it does **not** carry the full result's `report.format` (always `"markdown"`),
  so compare the three shared keys, not the whole object.
- Open one with `GET /api/results/{analysis_id}`.
- The list is **not filtered by who uploaded**: see
  [section 8](#8-retention-privacy-and-security) for what that means.

### 3.6 `DELETE /api/results/{analysis_id}`

Permanently removes an analysis: its result, its findings and its report.
Returns `204 No Content` with an empty body. It cannot be undone.

Returns `404 not_found` if the ID is unknown, malformed, expired or already
deleted (the same `404` in every case), so a second delete of the same ID is
a `404`, not an error to worry about. Browsers need the backend to allow
cross-origin `DELETE`, which it does (see [section 7](#7-cors)).

### 3.7 Accounts, sessions and administrators (optional; off by default)

Everything in this section applies **only when the operator sets
`BTLA_AUTH_MODE=required`** (which needs the SQLite database). With the default
`BTLA_AUTH_MODE=off` the API behaves exactly as sections 3.1 to 3.6 describe: no sign-in,
and `/api/auth/me` and the other account endpoints answer `404 not_found`. A client
should call `GET /api/auth/config` first and show a sign-in page only when
`auth_mode` is `required`.

**How a session works.** `POST /api/auth/login` returns a random token. Send it on
every later request as `Authorization: Bearer <token>`. Tokens are **not** accepted in
a URL, a cookie or a body, and the backend stores only a SHA-256 hash of each one. A
token lasts `BTLA_SESSION_TTL_SECONDS` (default 8 hours), ends at logout, at a password
change or reset (all other sessions), and when an administrator disables or deletes the
account. Keep it in memory or `sessionStorage`; it is a credential, so never log it or
put it in a URL.

**Public endpoints** (no token): `GET /api/health`, `GET /api/auth/config`,
`POST /api/auth/login`, `POST /api/auth/register`,
`POST /api/auth/password-reset/request`, `POST /api/auth/password-reset/confirm`.
**Every other `/api/` path needs a token**, including every endpoint of sections
3.2 to 3.6. A request without a valid token gets `401 unauthorized` **before its body is
read**, so an unauthenticated upload is never parsed or analysed.

**Ownership.** Each analysis belongs to the account that uploaded it. `GET /api/results`
lists only your own analyses, and reading, downloading the report of, or deleting
someone else's analysis gives the same `404 not_found` as an unknown ID. **Administrators
do not see other users' analyses either.** Analyses stored before accounts were enabled
belong to nobody and are not visible to any account (the operator can assign them with
`python -m src.auth adopt-old-analyses`).

| Method and path | Who | Request body | Success |
|---|---|---|---|
| `GET /api/auth/config` | anyone | none | `200` (below) |
| `POST /api/auth/login` | anyone | `{"email", "password"}` | `200` login response |
| `POST /api/auth/register` | anyone, only if `BTLA_REGISTRATION=open` | `{"email", "password"}` | `201 {"user": {...}}` (role is always `user`) |
| `POST /api/auth/logout` | signed in | none | `204` |
| `GET /api/auth/me` | signed in | none | `200` |
| `POST /api/auth/change-password` | signed in | `{"current_password", "new_password"}` | `204` |
| `POST /api/auth/password-reset/request` | anyone | `{"email"}` | `202 {"status": "accepted"}`, the same for known and unknown emails |
| `POST /api/auth/password-reset/confirm` | anyone | `{"token", "new_password"}` | `204` |
| `GET /api/admin/users` | admin | query `limit` (1 to 200, default 50), `offset` | `200` users list |
| `POST /api/admin/users` | admin | `{"email", "password", "role"?}` | `201 {"user": {...}}` |
| `PATCH /api/admin/users/{user_id}` | admin | `{"role"?, "is_active"?}` | `200 {"user": {...}}` |
| `DELETE /api/admin/users/{user_id}` | admin | none | `204`; also deletes that user's analyses |
| `GET /api/admin/metrics` | admin | none | `200` metrics (below) |

Request bodies are JSON; **unknown fields are refused** with `400 invalid_request`
(so a client cannot sneak in `"role": "admin"` when registering). Emails are compared
case-insensitively and lengths are capped (email 320, password 512 on login). The
password policy (reported by `GET /api/auth/config`) is 10 to 128 characters, not a
common password, and not containing the email's name; a refused password is
`400 invalid_request` with `details.field` `password` or `new_password`. A wrong
`current_password` is `400 invalid_request` with `details.field` `current_password`
(not `401`, so a client does not mistake it for an expired session).

**Rate limiting.** `POST /api/auth/login`, `POST /api/auth/register` and the two
`POST /api/auth/password-reset/` endpoints are limited per client address: at most
`BTLA_RATE_LIMIT_ATTEMPTS` calls (default 10) in any `BTLA_RATE_LIMIT_WINDOW_SECONDS`
(default 60), counted separately for sign-in, registration and password reset (the two
reset calls share one allowance). **Every call counts, successful or not.** The next call
gets `429 rate_limited` with a `Retry-After` header (whole seconds, readable from a listed
origin), and its body is never read. Other endpoints, `GET`s and the CORS preflight are not
limited, and a signed-in user is never locked out of the app by it. This is a **basic
safeguard, not a complete defence**: the counts live **in memory per server process** (a
restart or several processes each start fresh); the client address is the **TCP peer**
as the server reports it. `python -m src.web` starts uvicorn with proxy headers **off**, so
`X-Forwarded-For` is ignored (anyone can forge it) and behind a reverse proxy all clients
share the proxy's address and one allowance: limit at the proxy instead. If you start
`uvicorn` yourself with `--proxy-headers` and `FORWARDED_ALLOW_IPS`, the limiter uses the
address uvicorn reports, so list only proxies you control; and at most 10,000 client
addresses and 200,000 recorded calls are remembered, so a flood of fresh addresses (or very
large allowances) can make the limiter forget an older client's count. When a limit is hit the server logs one line per
group per minute, naming the group only, never the address or any credential.

**Sign-in failures are all the same.** An unknown email, a wrong password, a disabled
account and a temporarily locked account (after `BTLA_LOGIN_MAX_FAILURES` wrong passwords,
default 5, for `BTLA_LOGIN_LOCKOUT_SECONDS`, default 15 minutes) all give the one
`401 invalid_credentials`, so the API does not reveal which emails exist or when an
account is locked. Passwords are checked with scrypt (a deliberately slow hash) and are
never returned, logged or stored in the clear.

**Administrators.** The first one is created from the command line on the server
(`python -m src.auth create-admin EMAIL`). After that, an administrator can **promote** an
account to `admin` or create another administrator through the API (`role: "admin"` on
`PATCH` or `POST /api/admin/users`); registration never creates one. Role and `is_active`
changes take effect on the user's very next request, and every `/api/admin/` path answers a
non-admin with `403 admin_required` **before its body is read**, however malformed it is. The API refuses, with `409 conflict` and
`details.reason` `last_admin`, any change that would leave no active administrator.
`403 forbidden` with `details.reason` `admin_required` is what a non-admin gets from any
admin endpoint, and `registration_closed` is what registration gets while it is closed.

`GET /api/auth/config` (always available, even with accounts off):

<!-- example:auth-config -->
```json
{
  "auth_mode": "required",
  "registration": "closed",
  "password_min_length": 10,
  "password_max_length": 128,
  "password_reset_available": false
}
```

`POST /api/auth/login` response (the `token` here is an illustrative value; real ones
are random):

<!-- example:login-response -->
```json
{
  "token": "q7Zk2mXv9RcLw3TnB8yHfJd5GaPs1UeOxN4iVhYt6Kc",
  "token_type": "Bearer",
  "expires_at": "2026-12-11T13:30:08Z",
  "user": {
    "user_id": "11111111222233334444555555555555",
    "email": "alice@example.com",
    "role": "user"
  }
}
```

`GET /api/auth/me`:

<!-- example:me-response -->
```json
{
  "user": {
    "user_id": "11111111222233334444555555555555",
    "email": "alice@example.com",
    "role": "user"
  }
}
```

`GET /api/admin/users` (user IDs here are illustrative; `locked` says whether the account
is in a login lockout now; never a password hash):

<!-- example:admin-users-response -->
```json
{
  "items": [
    {
      "user_id": "aaaaaaaabbbbccccddddeeeeeeeeeeee",
      "email": "admin@example.com",
      "role": "admin",
      "is_active": true,
      "created_at": "2026-12-11T05:30:04Z",
      "last_login_at": "2026-12-11T05:30:12Z",
      "analyses_stored": 0,
      "locked": false
    },
    {
      "user_id": "11111111222233334444555555555555",
      "email": "alice@example.com",
      "role": "user",
      "is_active": true,
      "created_at": "2026-12-11T05:30:06Z",
      "last_login_at": "2026-12-11T05:30:09Z",
      "analyses_stored": 2,
      "locked": false
    }
  ],
  "total": 2,
  "limit": 50,
  "offset": 0
}
```

`GET /api/admin/metrics` returns **aggregate counts only**: no emails, no file names, no
log content, no tokens, no passwords or reset codes. Analyses past their retention
time are not counted (users can no longer fetch them), and every number in one response
comes from a single database snapshot. `events_last_24h` and `events_last_7d` map an event kind (`login_ok`, `login_failed`, `user_created`,
`analysis_created`, `analysis_deleted`, `password_changed`, `password_reset_requested`,
`password_reset_done`) to a count and omit kinds with no events. Usage events older than
90 days are deleted. The event counts are **best effort**: an event that cannot be written
(or a process that stops between saving an analysis and counting it) is simply missing, so
they are usage indicators, not an audit log. New event kinds can appear (compatible change).

<!-- example:admin-metrics-response -->
```json
{
  "users": {
    "total": 2,
    "active": 2,
    "disabled": 0,
    "admins": 1,
    "locked": 0,
    "logged_in_last_24h": 2
  },
  "sessions": {
    "active": 2
  },
  "analyses": {
    "stored": 2,
    "stored_without_owner": 0,
    "stored_bytes_analysed": 1858
  },
  "events_last_24h": {
    "analysis_created": 2,
    "login_failed": 1,
    "login_ok": 2,
    "user_created": 2
  },
  "events_last_7d": {
    "analysis_created": 2,
    "login_failed": 1,
    "login_ok": 2,
    "user_created": 2
  },
  "generated_at": "2026-12-11T05:30:23Z"
}
```

**Password reset by email is provider-dependent.** The reset flow and the reset-code
rules (single use, expires after `BTLA_RESET_TTL_SECONDS`, default 30 minutes, the newest
three codes stay valid at once so overlapping requests do not cancel each other, using one
ends the others, a rejected new password does not use the code up, and a successful reset
ends all sessions) are implemented and tested; the email is sent in the background so the
answer does not wait for the mail server (response time is still not guaranteed to be
identical for known and unknown addresses). Delivery uses **any SMTP server the operator
configures** (`BTLA_SMTP_HOST` and the settings in section 9): the connection is encrypted
(`starttls` or `ssl`, certificates verified, never silently downgraded to plain text), the
account name and password are read **only from environment variables**, and neither the
message (it holds the reset code), the password nor the server's reply text is ever logged or
put in an error. Plain (`none`) is accepted only for a server on the same machine. The
delivery code is tested against a fake server and a local socket server, **not against a real
provider such as Gmail or SES**, so try it with your provider before relying on it. Until
`BTLA_SMTP_HOST` is set, `POST /api/auth/password-reset/request` answers
`501 email_not_configured`, and `GET /api/auth/config` says `password_reset_available: false`;
hide the "forgot password" link in that case. Delivery failures are logged (class name only) and
the API answer stays `202`, so a failure does not reveal whether an address has an account.

Limits of the email path, all by design and all answered with the same `202`:
* **One reset email per account per 60 seconds.** A request inside that time (from any client
  address) sends nothing, so many addresses cannot flood one inbox. The earlier code stays valid.
* **Bounded sending.** At most 4 emails are sent at once and 100 may be waiting; a request over
  that is dropped and logged (count only). Accepted emails are finished when the server exits
  normally, but a crash can lose queued ones.
* **Addresses are plain ASCII** (an apostrophe is fine, `O'Brien@example.com`); an account with a
  non-ASCII address gets no reset email (internationalised addresses need SMTPUTF8, which is not
  supported) and the failure is logged.
* **Email can arrive late.** If the mail server delays a message past `BTLA_RESET_TTL_SECONDS`, the
  code in it has expired and the person must ask again; the message says how long it lasts. Likewise
  a fourth overlapping request makes the oldest code invalid, which is not mentioned in its email.

A one-time-code second factor (email OTP at sign-in) is **not implemented**.

### 3.8 Comparing two builds (regression check)

Compares an older build (**baseline**, "N-1") with a newer build (**candidate**, "N") and says
which known problems are **new**, which are **fixed**, and which are **still present** (and
whether they got worse or better). It works on two analyses that already exist, so the flow is:
upload the baseline log with `POST /api/analyze`, upload the candidate log the same way, then
call the endpoints below with the two `analysis_id` values. Both analyses also appear in the
history as normal analyses. Nothing new is stored by a comparison.

| Method and path | Returns |
|---|---|
| `GET /api/compare` | `200` JSON, the comparison object below |
| `GET /api/compare/report` | `200` Markdown download of the same comparison |

Query parameters (the same for both):

| Parameter | Required | Meaning |
|---|---|---|
| `baseline` | yes | `analysis_id` of the older build |
| `candidate` | yes | `analysis_id` of the newer build |
| `baseline_label` | no | Name to show for the baseline (for example `Build 41`). Default `Baseline (N-1)` |
| `candidate_label` | no | Name to show for the candidate. Default `Candidate (N)` |

Labels are cleaned by the server: control and invisible characters are removed, MAC addresses
are masked, white space is collapsed and the text is cut to 60 characters. Show the label from
the response, not the one you sent.

**Rules**

- Both analyses must belong to the caller. With accounts on, another user's analysis is
  reported exactly like one that does not exist, and the sign-in rules of section 3.7 apply
  (`401 unauthorized` without a session).
- Problems are matched **by detection rule** (`rule`). Only problems that a rule detects are
  compared. Error lines that no rule matches are only counted (`unmatched_errors`).
- Counts are matching log lines, so they depend on how long each log is. Use `per_1000` (the
  count per 1,000 log entries) to compare logs of different length; `warnings` says when the
  sizes differ a lot.
- Only `GET` is allowed (`405 method_not_allowed` otherwise).

**Errors**

| HTTP | `code` | When | `details` |
|---|---|---|---|
| 400 | `invalid_request` | `baseline` or `candidate` is missing, is not 32 lowercase hex characters, or both are the same analysis | `{"field": "baseline"}` or `{"field": "candidate"}` |
| 404 | `not_found` | An analysis does not exist, has expired, was deleted, or is not yours | `{"field": "baseline"}` or `{"field": "candidate"}` |
| 401 | `unauthorized` | Accounts are required and there is no valid session | `{}` |
| 500 | `internal_error` | Unexpected failure (no internal details) | `{}` |

The report download has the same query parameters and errors.

**Example** (a real comparison of the synthetic `sample_logs/compare_baseline.log` and
`compare_candidate.log`, labelled `Build 41` and `Build 42`):

<!-- example:compare-response -->
```json
{
  "schema_version": "1.0",
  "generated_at": "2026-12-11T05:30:00Z",
  "baseline": {
    "analysis_id": "c0ffee01c0ffee01c0ffee01c0ffee01",
    "label": "Build 41",
    "source": "compare_baseline.log",
    "generated_at": "2026-12-11T03:30:00Z",
    "total_entries": 15,
    "severity_counts": {
      "ERROR": 5,
      "WARNING": 0,
      "INFO": 10
    },
    "finding_count": 5,
    "time_span": {
      "first": "0.000000",
      "last": "30.000003"
    },
    "kernel_version": "6.11.4-300.fc41.x86_64",
    "redacted": true
  },
  "candidate": {
    "analysis_id": "c0ffee02c0ffee02c0ffee02c0ffee02",
    "label": "Build 42",
    "source": "compare_candidate.log",
    "generated_at": "2026-12-11T04:30:00Z",
    "total_entries": 19,
    "severity_counts": {
      "ERROR": 9,
      "WARNING": 1,
      "INFO": 9
    },
    "finding_count": 5,
    "time_span": {
      "first": "0.000000",
      "last": "30.000003"
    },
    "kernel_version": "6.12.1-200.fc41.x86_64",
    "redacted": true
  },
  "verdict": {
    "status": "fail",
    "outcome": "mixed",
    "reasons": [
      "New error-level problem: Connection refused or failed (1x)",
      "Error-level problem got worse: HCI command timeout (from 2x to 5x)"
    ]
  },
  "summary": {
    "new": 2,
    "fixed": 2,
    "still_present": 3,
    "worse": 1,
    "better": 1,
    "same": 1
  },
  "problems": [
    {
      "rule": "connection_refused",
      "title": "Connection refused or failed",
      "category": "connection",
      "severity": "ERROR",
      "advice": "The remote device rejected or dropped the connection. Check it is powered, in range, not connected elsewhere, and still paired.",
      "status": "new",
      "trend": null,
      "delta": 1,
      "baseline": null,
      "candidate": {
        "count": 1,
        "per_1000": 52.63,
        "first_seen": {
          "timestamp": "19.554901",
          "source": null,
          "message": "bluetoothd[812]: Connection refused (111) for <MAC>"
        },
        "last_seen": {
          "timestamp": "19.554901",
          "source": null,
          "message": "bluetoothd[812]: Connection refused (111) for <MAC>"
        }
      }
    },
    {
      "rule": "pairing_problem",
      "title": "Pairing problem",
      "category": "pairing",
      "severity": "WARNING",
      "advice": "Pairing did not complete. Remove the device from both sides ('bluetoothctl remove <MAC>') and pair again.",
      "status": "new",
      "trend": null,
      "delta": 2,
      "baseline": null,
      "candidate": {
        "count": 2,
        "per_1000": 105.26,
        "first_seen": {
          "timestamp": "16.770456",
          "source": null,
          "message": "bluetoothd[812]: Pairing failed with device <MAC>"
        },
        "last_seen": {
          "timestamp": "17.205310",
          "source": null,
          "message": "bluetoothd[812]: Retrying pairing with device <MAC>"
        }
      }
    },
    {
      "rule": "hci_command_timeout",
      "title": "HCI command timeout",
      "category": "hci",
      "severity": "ERROR",
      "advice": "The controller stopped answering HCI commands. Check the adapter firmware and USB power management (try a different port, 'usbcore.autosuspend=-1'), then reload the driver.",
      "status": "still_present",
      "trend": "worse",
      "delta": 3,
      "baseline": {
        "count": 2,
        "per_1000": 133.33,
        "first_seen": {
          "timestamp": "9.730114",
          "source": "Bluetooth",
          "message": "hci0: command 0x0c03 tx timeout"
        },
        "last_seen": {
          "timestamp": "18.903366",
          "source": "Bluetooth",
          "message": "hci0: command 0x0c03 tx timeout"
        }
      },
      "candidate": {
        "count": 5,
        "per_1000": 263.16,
        "first_seen": {
          "timestamp": "7.310987",
          "source": "Bluetooth",
          "message": "hci0: command 0x0c03 tx timeout"
        },
        "last_seen": {
          "timestamp": "13.100875",
          "source": "Bluetooth",
          "message": "hci0: command 0x0c03 tx timeout"
        }
      }
    },
    {
      "rule": "controller_reset",
      "title": "Controller reset or hardware error",
      "category": "controller",
      "severity": "WARNING",
      "advice": "The controller was reset or reported a hardware error. This is often recovery from an earlier failure: look at the entries just before it.",
      "status": "still_present",
      "trend": "same",
      "delta": 0,
      "baseline": {
        "count": 1,
        "per_1000": 66.67,
        "first_seen": {
          "timestamp": "21.114520",
          "source": "Bluetooth",
          "message": "hci0: Controller reset complete"
        },
        "last_seen": {
          "timestamp": "21.114520",
          "source": "Bluetooth",
          "message": "hci0: Controller reset complete"
        }
      },
      "candidate": {
        "count": 1,
        "per_1000": 52.63,
        "first_seen": {
          "timestamp": "15.640021",
          "source": "Bluetooth",
          "message": "hci0: Controller reset complete"
        },
        "last_seen": {
          "timestamp": "15.640021",
          "source": "Bluetooth",
          "message": "hci0: Controller reset complete"
        }
      }
    },
    {
      "rule": "hci_opcode_failed",
      "title": "HCI opcode failed",
      "category": "hci",
      "severity": "ERROR",
      "advice": "A specific HCI command was rejected or timed out (-110 means timeout). Note the opcode and compare it with the Bluetooth specification and the vendor firmware notes.",
      "status": "still_present",
      "trend": "better",
      "delta": -1,
      "baseline": {
        "count": 2,
        "per_1000": 133.33,
        "first_seen": {
          "timestamp": "9.730490",
          "source": "Bluetooth",
          "message": "hci0: Opcode 0x0c03 failed: -110"
        },
        "last_seen": {
          "timestamp": "18.903701",
          "source": "Bluetooth",
          "message": "hci0: Opcode 0x0c03 failed: -110"
        }
      },
      "candidate": {
        "count": 1,
        "per_1000": 52.63,
        "first_seen": {
          "timestamp": "13.101333",
          "source": "Bluetooth",
          "message": "hci0: Opcode 0x0c03 failed: -110"
        },
        "last_seen": {
          "timestamp": "13.101333",
          "source": "Bluetooth",
          "message": "hci0: Opcode 0x0c03 failed: -110"
        }
      }
    },
    {
      "rule": "firmware_load_failure",
      "title": "Firmware load failure",
      "category": "firmware",
      "severity": "ERROR",
      "advice": "The kernel could not load adapter firmware. Install or update 'linux-firmware' and check the file named in the message exists under /lib/firmware.",
      "status": "fixed",
      "trend": null,
      "delta": -1,
      "baseline": {
        "count": 1,
        "per_1000": 66.67,
        "first_seen": {
          "timestamp": "4.118850",
          "source": "Bluetooth",
          "message": "hci0: Direct firmware load for intel/ibt-19-0-4.sfi failed with error -2"
        },
        "last_seen": {
          "timestamp": "4.118850",
          "source": "Bluetooth",
          "message": "hci0: Direct firmware load for intel/ibt-19-0-4.sfi failed with error -2"
        }
      },
      "candidate": null
    },
    {
      "rule": "acl_unknown_handle",
      "title": "Data for an unknown connection",
      "category": "connection",
      "severity": "WARNING",
      "advice": "Data arrived for a connection the kernel no longer knows, usually right after a disconnect. One or two are harmless; many suggest an unstable link or controller.",
      "status": "fixed",
      "trend": null,
      "delta": -2,
      "baseline": {
        "count": 2,
        "per_1000": 133.33,
        "first_seen": {
          "timestamp": "14.221007",
          "source": "Bluetooth",
          "message": "hci0: ACL packet for unknown connection handle 12"
        },
        "last_seen": {
          "timestamp": "24.500012",
          "source": "Bluetooth",
          "message": "hci0: SCO packet for unknown connection handle 7"
        }
      },
      "candidate": null
    }
  ],
  "categories": [
    {
      "category": "pairing",
      "new": 1,
      "fixed": 0,
      "still_present": 0,
      "baseline_count": 0,
      "candidate_count": 2,
      "outcome": "regressed"
    },
    {
      "category": "connection",
      "new": 1,
      "fixed": 1,
      "still_present": 0,
      "baseline_count": 2,
      "candidate_count": 1,
      "outcome": "mixed"
    },
    {
      "category": "hci",
      "new": 0,
      "fixed": 0,
      "still_present": 2,
      "baseline_count": 4,
      "candidate_count": 6,
      "outcome": "mixed"
    },
    {
      "category": "controller",
      "new": 0,
      "fixed": 0,
      "still_present": 1,
      "baseline_count": 1,
      "candidate_count": 1,
      "outcome": "unchanged"
    },
    {
      "category": "firmware",
      "new": 0,
      "fixed": 1,
      "still_present": 0,
      "baseline_count": 1,
      "candidate_count": 0,
      "outcome": "improved"
    }
  ],
  "severity_counts": {
    "ERROR": {
      "baseline": 5,
      "candidate": 9,
      "delta": 4
    },
    "WARNING": {
      "baseline": 0,
      "candidate": 1,
      "delta": 1
    },
    "INFO": {
      "baseline": 10,
      "candidate": 9,
      "delta": -1
    }
  },
  "log_size": {
    "baseline_entries": 15,
    "candidate_entries": 19,
    "ratio": 1.27,
    "comparable": true
  },
  "unmatched_errors": {
    "baseline": 0,
    "candidate": 1
  },
  "warnings": [
    {
      "code": "more_unmatched_errors",
      "message": "The candidate has more error lines that no known rule matches (0 before, 1 now). Read them in the candidate's log entries: they may be a new problem this tool does not detect yet."
    }
  ],
  "report": {
    "available": true,
    "filename": "bluetooth-compare-c0ffee01-c0ffee02.md",
    "url": "/api/compare/report?baseline=c0ffee01c0ffee01c0ffee01c0ffee01&candidate=c0ffee02c0ffee02c0ffee02c0ffee02&baseline_label=Build+41&candidate_label=Build+42"
  }
}
```

**The comparison object**

| Field | Type | Meaning |
|---|---|---|
| `schema_version` | string | Contract version of this object (`"1.0"`) |
| `generated_at` | string | When the comparison was made (UTC, ISO 8601) |
| `baseline` / `candidate` | object | The two builds (fields below) |
| `baseline.analysis_id`, `candidate.analysis_id` | string | The analysis IDs you sent |
| `label` | string | Cleaned display name of the build |
| `source` | string | Name of the uploaded log file |
| `generated_at` (inside a build) | string | When that analysis ran |
| `total_entries` | integer | Log lines analysed |
| `severity_counts` | object | Integers for `ERROR`, `WARNING`, `INFO` |
| `finding_count` | integer | Number of known problems found in that build |
| `time_span` | object | `first` and `last` log timestamp, as logged (strings or `null`) |
| `kernel_version` | string \| null | The kernel version from that log's boot banner (`Linux version 6.12.1-200.fc41.x86_64 ...`), or `null` when the log has no banner. Only the version word; never the build host or user |
| `redacted` | boolean | Whether that analysis masked MAC addresses |
| `verdict.status` | string | `pass` or `fail`. `fail` when an **error-level** problem is new or got worse. Warnings alone never fail |
| `verdict.outcome` | string | `regressed`, `improved`, `mixed` or `unchanged`: what changed, whatever the policy |
| `verdict.reasons` | array of strings | Why it failed (empty on pass). Safe to show |
| `summary` | object | Integers `new`, `fixed`, `still_present`, `worse`, `better`, `same` |
| `problems` | array | One row per problem found in either build, **regressions first** (new, then worse, then same, better, fixed; errors before warnings) |
| `categories` | array | One row per Bluetooth area, regressions first (fields below) |
| `severity_counts` (top level) | object | For each of `ERROR`, `WARNING`, `INFO`: `baseline`, `candidate` and `delta` |
| `log_size` | object | `baseline_entries`, `candidate_entries`, `ratio` (larger divided by smaller, `null` if a log is empty) and `comparable` (`true` when the ratio is at most 3) |
| `unmatched_errors` | object | `baseline` and `candidate`: error lines that no rule matched, or `null` when the result does not carry every error line |
| `warnings` | array | Notes for the reader: `code` and `message` (codes below) |
| `report` | object | `available`, `filename` and `url` of the Markdown download, relative to the base URL |

A row of `problems`:

| Field | Type | Meaning |
|---|---|---|
| `rule` | string | Detection rule id (see the rule table in section 4) |
| `title` | string | Human title |
| `category` | string | Area, for example `hci`, `firmware`, `pairing` |
| `severity` | string | `ERROR` or `WARNING` for the built-in rules (`INFO` only for a custom rule). Only `ERROR` can fail the verdict |
| `advice` | string | Suggested first step |
| `status` | string | `new` (only in the candidate), `fixed` (only in the baseline) or `still_present` |
| `trend` | string \| null | `worse`, `better` or `same` for `still_present`; `null` otherwise |
| `delta` | integer | Candidate count minus baseline count (negative is better) |
| `baseline` / `candidate` | object \| null | `null` when the problem is not in that build; otherwise `count`, `per_1000` (number or `null`), `first_seen` and `last_seen` |
| `first_seen` / `last_seen` | object \| null | An example line: `timestamp`, `source`, `message` (MAC addresses masked as in the analysis) |

A row of `categories`: `category`, `new`, `fixed`, `still_present` (integers),
`baseline_count`, `candidate_count` (matching lines) and `outcome` (as `verdict.outcome`, for
that area).

`warnings[].code` is one of: `identical_logs` (the two look the same, check the selection),
`different_log_sizes` (counts are not directly comparable), `candidate_looks_older` (the
candidate log is entirely older than the baseline, and both have ISO timestamps: check they
are not swapped), `redaction_differs` (one masks MAC addresses, the other does not) and
`more_unmatched_errors` (the candidate has more error lines that no rule recognises),
`kernel_version_unknown` (at least one log has no kernel banner, so the order of the builds cannot be confirmed from it), `same_kernel_version` (both logs report the same kernel; they may be the same build) and `candidate_kernel_older` (the candidate's kernel number is lower than the baseline's, compared as numbers such as 6.10.2 over 6.9.5: check they are not swapped). Kernel warnings never change the verdict.

**Report download** (`GET /api/compare/report`): `Content-Type: text/markdown; charset=utf-8`,
`Content-Disposition: attachment; filename="bluetooth-compare-<8 baseline id chars>-<8 candidate
id chars>.md"` (the same name is in `report.filename`), `Cache-Control: no-store`.

**Command line** (same engine and limits, no server needed):
`python -m src.compare_cli OLD.log NEW.log [--format text|json|markdown] [--baseline-label NAME]
[--candidate-label NAME] [-o FILE] [--fail-on-regression]`. Exit status `0` compared, `1` the
verdict is `fail` and `--fail-on-regression` was given, `2` a file or option problem.

**Limits of this version:** problems are matched by rule only (no line-by-line comparison of
messages), so a failure that no rule detects is only visible as an increase in
`unmatched_errors`. Two comparisons of the same pair are not saved; compare again any time.

## 4. The analysis result object

Returned by `POST /api/analyze` and `GET /api/results/{analysis_id}`.

| Field | Type | Meaning |
|---|---|---|
| `schema_version` | string | Contract version of this object (`"1.0"`) |
| `analysis_id` | string | 32 hex characters |
| `generated_at` | string | When the analysis ran (UTC, ISO 8601) |
| `redacted` | boolean | `true` when MAC addresses were masked as `<MAC>` (the default); `false` only if the upload asked for `redact=false` |
| `source` | string | Sanitised upload file name (path removed, MACs always masked) |
| `upload.size_bytes` | integer | Size of the upload |
| `upload.unrecognised_lines` | integer | Lines not in a known log format (analysed as plain text) |
| `upload.truncated_lines` | integer | Lines cut to `max_line_length` |
| `total_entries` | integer | Non-blank lines analysed |
| `severity_counts` | object | Integers for **all three** keys `ERROR`, `WARNING`, `INFO` |
| `time_span.first` / `.last` | string \| null | First and last log timestamp found (as logged) |
| `kernel_version` | string \| null | Kernel version from the boot banner (`Linux version X ...`; optionally after a `[ uptime]` prefix), or `null` when the log has none (dmesg loses it when its buffer wraps; `journalctl -k -b` keeps it). Only the version word is kept. Analyses stored before this field existed read as `null` |
| `sources` | object | Entry count per source (for example `Bluetooth`, `bluetoothd`); `(unknown)` if none |
| `finding_count` | integer | Length of `findings` |
| `top_problems` | array | Most repeated ERROR/WARNING messages, see below |
| `findings` | array | Detected known failure patterns, see below |
| `first_errors` | array | The first 10 ERROR-level log entries, see *entry* below |
| `warnings` | array | Notes about the upload that did not stop the analysis |
| `entries` | array | The log entries themselves, with severity and matched rules, see below |
| `entries_total` | integer | Number of entries in the analysed log (equals `total_entries`) |
| `entries_truncated` | boolean | `true` when `entries` holds fewer than `entries_total` |
| `report.available` | boolean | `true` when a report can be downloaded |
| `report.format` | string | `"markdown"` |
| `report.filename` | string | Suggested download file name |
| `report.url` | string | Relative URL of the report |

**`top_problems[]`**: repeated problems with numbers and addresses
normalised so repeats group (`0x0c03` becomes `<HEX>`):
`message` (string), `severity` (`ERROR`\|`WARNING`), `count` (integer).
Ordered by `count` descending, then by `message`.

**`findings[]`**: one item per detection rule that matched at least once:

| Field | Type | Meaning |
|---|---|---|
| `rule` | string | Stable rule identifier |
| `title` | string | Human-readable name |
| `category` | string | Group, for example `hci`; treat as an open set of strings |
| `severity` | string | Severity of the failure itself (`ERROR`, `WARNING` or `INFO`) |
| `count` | integer | Number of matching log entries |
| `advice` | string | A suggested first troubleshooting step |
| `first_seen` | entry | First matching log entry |
| `last_seen` | entry | Last matching log entry (equals `first_seen` when `count` is 1) |

**entry** (used by `first_seen`, `last_seen` and `first_errors`):
`timestamp` (string \| null), `source` (string \| null), `message` (string, masked
unless `redacted` is `false`).

**`entries[]`**: the log lines, in log order. Each item is an *entry* plus:

| Field | Type | Meaning |
|---|---|---|
| `severity` | string | `ERROR`, `WARNING` or `INFO`. Taken from the log's real priority when it has one (`journalctl -o json`, `dmesg -x`/`-r`), otherwise from keywords |
| `rules` | array of string | `rule` names of the `findings` this entry matched (empty if none) |

At most `limits.max_result_entries` entries are returned (default 2000). When the
log has more, **errors are kept first, then warnings, then the rest**, and the
chosen entries stay in log order; `entries_truncated` is then `true` and
`entries_total` tells you how many there were. Show a notice such as "Showing
2,000 of 14,310 entries". Every entry still counts in `severity_counts`,
`sources` and the findings.

**`warnings[]`**: `code` (string), `message` (string), `count` (integer \| null).
Codes in v1.0: `truncated_lines`, `unrecognised_lines`, `invalid_utf8`, and `unredacted`
(only when the upload asked for `redact=false`: MAC addresses are not masked in the result,
its report and the saved history entry).
Show `message` to the user; use `code` for logic.

### Built-in detection rules

These are the rules active by default. The backend operator can replace them
with a rules file, so treat `rule` and `category` as open sets of strings.

| Rule id | Category | Severity | Title |
|---|---|---|---|
| `hci_command_timeout` | `hci` | ERROR | HCI command timeout |
| `hci_opcode_failed` | `hci` | ERROR | HCI opcode failed |
| `firmware_load_failure` | `firmware` | ERROR | Firmware load failure |
| `connection_refused` | `connection` | ERROR | Connection refused or failed |
| `pairing_problem` | `pairing` | WARNING | Pairing problem |
| `set_mode_failed` | `adapter` | ERROR | Adapter mode change failed |
| `rfkill_blocked` | `adapter` | ERROR | Adapter blocked by rfkill |
| `no_adapter` | `adapter` | ERROR | No Bluetooth adapter available |
| `controller_reset` | `controller` | WARNING | Controller reset or hardware error |
| `controller_not_accepting_commands` | `controller` | ERROR | Controller stopped accepting commands |
| `hci_frame_reassembly_failed` | `hci` | ERROR | HCI frame reassembly failed |
| `hci_link_tx_timeout` | `hci` | ERROR | Link transmit timeout (stalled connection) |
| `hci_unexpected_event` | `hci` | WARNING | Unexpected HCI event |
| `usb_transport_error` | `adapter` | ERROR | USB transport error |
| `acl_unknown_handle` | `connection` | WARNING | Data for an unknown connection |
| `profile_connect_failed` | `connection` | ERROR | Profile connection failed |
| `l2cap_data_error` | `connection` | WARNING | L2CAP data dropped or rejected |
| `controller_reset_failed` | `controller` | ERROR | Controller reset failed |
| `vendor_command_failed` | `controller` | ERROR | Vendor control command failed or timed out |
| `page_timeout` | `connection` | ERROR | Remote device did not answer (page timeout) |
| `vendor_setup_failed` | `controller` | ERROR | Adapter setup command failed (vendor driver) |
| `hci_malformed_data` | `hci` | WARNING | Malformed or corrupted HCI data |
| `scan_or_advertising_failed` | `adapter` | WARNING | Scanning or advertising failed |
| `soc_setup_failed` | `controller` | ERROR | Qualcomm or MediaTek adapter setup failed |

## 5. Errors

Every error uses this envelope and an appropriate HTTP status:

```json
{ "error": { "code": "file_too_large", "message": "...", "details": { } } }
```

- `code`: stable, machine-readable. **Use this for logic.**
- `message`: human-readable English. Safe to show to the user; wording may change.
- `details`: object, always present (empty when there is nothing to add).

| HTTP | `code` | When | `details` |
|---|---|---|---|
| 400 | `missing_file` | No part named `file`, or it is not a file | `{}` |
| 400 | `empty_file` | File is empty, whitespace only, or has no log lines | `{}` |
| 400 | `invalid_request` | Malformed request (for example broken multipart), an invalid `redact` value, or a bad `limit` / `offset` | `{}`, or `field` naming the parameter |
| 404 | `not_found` | Unknown ID, malformed ID, expired or deleted result (or **another user's** analysis, with accounts on), or unknown endpoint | `{}` |
| 403 | `forbidden` | The request's `Host` is not allowed (DNS-rebinding protection), or a write comes from a web page whose origin is not allowed (section 7); with accounts on, also an admin endpoint used by a non-admin, or registration while it is closed | `reason`: `host`, `origin`, `admin_required` or `registration_closed` |
| 405 | `method_not_allowed` | Wrong HTTP method for the endpoint | `{}` |
| 413 | `file_too_large` | Upload exceeds the byte limit, or has more lines than the line limit | `max_bytes`, `received_bytes` (when known), or `max_lines` |
| 415 | `unsupported_file_content` | File is binary or not UTF-8 text | `{}` |
| 401 | `unauthorized` | Accounts are on (section 3.7) and the request has no valid `Authorization: Bearer` token (missing, malformed, expired, logged out, or the account was disabled). Carries `WWW-Authenticate: Bearer` | `{}` |
| 401 | `invalid_credentials` | `POST /api/auth/login` failed. The same answer for an unknown email, a wrong password, a disabled account and a locked account | `{}` |
| 409 | `conflict` | The email is already registered, or the change would leave no active administrator | `reason`: `email_taken` or `last_admin` |
| 400 | `invalid_token` | A password-reset code is wrong, already used or expired | `{}` |
| 501 | `email_not_configured` | Password reset was requested but the operator has not connected an email provider | `{}` |
| 429 | `rate_limited` | Too many sign-in, registration or password-reset calls from this client address in the current window (section 3.7). Carries `Retry-After` | `{}` |
| 500 | `internal_error` | Unexpected backend failure, including the session store being unreadable while accounts are on (details are logged, not returned) | `{}` |
| 408 | `request_timeout` | `POST /api/analyze` only: the upload's body was too slow. Either no data arrived for `BTLA_UPLOAD_IDLE_TIMEOUT_SECONDS` (default 30), or receiving the whole body took longer than `BTLA_UPLOAD_TOTAL_TIMEOUT_SECONDS` (default 300). Nothing was analysed or stored; upload again, on a faster connection if it keeps happening | `reason` (`idle` or `total`), `timeout_seconds` (the limit that was exceeded) |
| 507 | `storage_full` | `POST /api/analyze` only, when the database is used: saving this analysis would pass your own storage quota (`details.scope` `user`), the server's total stored-data budget (`server`), or leave the server below its free-disk reserve, or the disk is full (`disk`). **Nothing was stored and nothing already stored was changed.** Delete older analyses (`user`) or retry later / tell the administrator (`server`, `disk`). The message carries no sizes. Limits: `BTLA_USER_QUOTA_BYTES`, `BTLA_STORAGE_BUDGET_BYTES`, `BTLA_MIN_FREE_DISK_BYTES` | `scope` |
| 503 | `busy` | `POST /api/analyze` only: as many uploads as `BTLA_MAX_CONCURRENT_UPLOADS` are already being handled. Nothing was read or stored; retry after the `Retry-After` header (seconds) | `max_concurrent_uploads` |

Examples:

<!-- example:error-missing-file -->
```json
{
  "error": {
    "code": "missing_file",
    "message": "No log file was received. Send it as multipart/form-data in a field named 'file'.",
    "details": {}
  }
}
```

<!-- example:error-empty-file -->
```json
{
  "error": {
    "code": "empty_file",
    "message": "The file is empty.",
    "details": {}
  }
}
```

<!-- example:error-file-too-large -->
```json
{
  "error": {
    "code": "file_too_large",
    "message": "The file is larger than the 5242880 byte limit.",
    "details": {
      "max_bytes": 5242880,
      "received_bytes": 5242881
    }
  }
}
```

<!-- example:error-unsupported-content -->
```json
{
  "error": {
    "code": "unsupported_file_content",
    "message": "The file looks binary (it contains NUL bytes). Upload a plain-text UTF-8 log, for example the output of 'dmesg' or 'journalctl'.",
    "details": {}
  }
}
```

<!-- example:error-invalid-request -->
```json
{
  "error": {
    "code": "invalid_request",
    "message": "The request could not be understood.",
    "details": {}
  }
}
```

<!-- example:error-not-found -->
```json
{
  "error": {
    "code": "not_found",
    "message": "No analysis with this ID exists. It may have expired.",
    "details": {}
  }
}
```

<!-- example:error-method-not-allowed -->
```json
{
  "error": {
    "code": "method_not_allowed",
    "message": "This endpoint does not support that HTTP method.",
    "details": {}
  }
}
```

<!-- example:error-forbidden -->
```json
{
  "error": {
    "code": "forbidden",
    "message": "This request was refused because its Host is not one this server answers to. Open the app through localhost, or list the name in BTLA_ALLOWED_HOSTS.",
    "details": {
      "reason": "host"
    }
  }
}
```

<!-- example:error-internal -->
```json
{
  "error": {
    "code": "internal_error",
    "message": "An unexpected error occurred. The analysis was not completed.",
    "details": {}
  }
}
```

<!-- example:error-unauthorized -->
```json
{
  "error": {
    "code": "unauthorized",
    "message": "Sign in to use this endpoint.",
    "details": {}
  }
}
```

<!-- example:error-invalid-credentials -->
```json
{
  "error": {
    "code": "invalid_credentials",
    "message": "The email or password is wrong.",
    "details": {}
  }
}
```

<!-- example:error-conflict -->
```json
{
  "error": {
    "code": "conflict",
    "message": "An account with that email already exists.",
    "details": {
      "reason": "email_taken"
    }
  }
}
```

<!-- example:error-invalid-token -->
```json
{
  "error": {
    "code": "invalid_token",
    "message": "The reset code is invalid or has expired.",
    "details": {}
  }
}
```

<!-- example:error-email-not-configured -->
```json
{
  "error": {
    "code": "email_not_configured",
    "message": "Password reset by email is not set up on this server.",
    "details": {}
  }
}
```

<!-- example:error-rate-limited -->
```json
{
  "error": {
    "code": "rate_limited",
    "message": "Too many attempts. Please wait a moment and try again.",
    "details": {}
  }
}
```

<!-- example:error-storage-full -->
```json
{
  "error": {
    "code": "storage_full",
    "message": "Your stored analyses use your whole storage allowance. Delete some analyses and try again.",
    "details": {
      "scope": "user"
    }
  }
}
```

<!-- example:error-busy -->
```json
{
  "error": {
    "code": "busy",
    "message": "The server is analysing other uploads right now. Please try again in a few seconds.",
    "details": {
      "max_concurrent_uploads": 4
    }
  }
}
```

<!-- example:error-request-timeout -->
```json
{
  "error": {
    "code": "request_timeout",
    "message": "The upload was cancelled because no data arrived for 30 seconds.",
    "details": {
      "reason": "idle",
      "timeout_seconds": 30
    }
  }
}
```

For `413`, `received_bytes` is `null` when the request was rejected before the
whole file had been received (an oversized upload is cut off while streaming, so its
real size is not known). It is a number when the file arrived in full but was still
over the limit (a file only slightly over it).

## 6. Validation rules and upload restrictions

| Rule | Value (default; read the live values from `/api/health`) |
|---|---|
| Field name | `file` (exactly one file is analysed) |
| Maximum upload size | 5 242 880 bytes (5 MiB); enforced on the request body as it streams |
| Empty file | Rejected (`empty_file`), also whitespace only |
| Content | Plain UTF-8 text only. Any NUL byte rejects the file (this also catches UTF-16 and most binary formats); a file with more than 10 % undecodable bytes is rejected (`unsupported_file_content`) |
| Few bad bytes | Accepted, replaced, and reported as warning `invalid_utf8` |
| Maximum line length | 4 096 characters; longer lines are truncated and reported as warning `truncated_lines` |
| Concurrent uploads | 4 (`BTLA_MAX_CONCURRENT_UPLOADS`). The next `POST /api/analyze` is refused at once with `503 busy` and a `Retry-After` header, **before its body is read**; there is no queue. The limit counts uploads from the moment they arrive until their response is complete, and applies to this endpoint only (health, results, reports and deletes are never refused for it). Show `message` and offer to retry |
| Upload speed | Receiving the body of `POST /api/analyze` must not stall for more than 30 s (`BTLA_UPLOAD_IDLE_TIMEOUT_SECONDS`; the wait for the first byte counts) and must finish within 300 s (`BTLA_UPLOAD_TOTAL_TIMEOUT_SECONDS`), otherwise `408 request_timeout`. The timers stop when the body is complete, so the analysis time does not count. This keeps a slow or stalled client from holding one of the upload slots |
| Maximum number of lines | 200 000; a file with more is rejected (`413 file_too_large`, `details.max_lines`). Without this, a 5 MiB file of one-character lines costs about 13 s of CPU and 700 MB of memory |
| File name / extension | Not restricted. The name is only displayed; it is sanitised (directories, control, invisible and line-separator characters removed, MAC addresses masked, at most 255 characters) |
| Log formats | `dmesg` (plain, `-T`, `-x`, `-r`), `journalctl` short, `short-iso` and `-o json`, and syslog-style lines. Other lines are kept and reported as `unrecognised_lines` |

The frontend should **also** check size (using `limits.max_upload_bytes`) before
uploading, so users get instant feedback; the backend always enforces the limits.

**Tip for the best results:** logs that carry the real log level are classified
more accurately. Collect them with `dmesg -x` or `journalctl -u bluetooth -o json`.
Logs without a level fall back to keyword matching.

## 7. CORS

Browsers only let a page call an API on another origin if the API allows it.
By default the backend allows these origins (local development):

`http://localhost:3000`, `http://127.0.0.1:3000`, `http://localhost:5173`,
`http://127.0.0.1:5173`, `http://localhost:8080`, `http://127.0.0.1:8080`

Any other origin must be configured by the operator with the environment
variable `BTLA_CORS_ORIGINS` (comma-separated, no trailing slash). Allowed
methods: `GET`, `POST`, `PATCH`, `DELETE`, `OPTIONS`; allowed request headers include `Authorization`. The response headers `Location`,
`Content-Disposition` and `Retry-After` are exposed to browser scripts. Credentials
(cookies) are not used: the session token travels in the `Authorization` header, so a `401` is readable from a listed origin like any other answer.

`BTLA_CORS_ORIGINS=*` is refused unless `BTLA_ALLOW_ANY_ORIGIN=yes` is also set:
the API has no login, so a wildcard would let **any website the user visits** read
and delete the saved analyses.

**Cross-site and rebinding protection (all responses).** Two checks run before any
endpoint, and answer `403 forbidden` (with the contract's error envelope):

- the `Host` header must name a host the server answers to: `localhost`,
  `127.0.0.1` and `::1` by default, or those in `BTLA_ALLOWED_HOSTS`. This stops a
  web page from reaching the API through *DNS rebinding*, where the page's own
  domain is pointed at `127.0.0.1`. A client that is not on this computer, or a
  proxy, must be added to `BTLA_ALLOWED_HOSTS` (a name or address, no port, or `*`);
- a `POST` or `DELETE` that carries an `Origin` header (every browser sends one on
  cross-site requests) is refused unless that origin is listed in
  `BTLA_CORS_ORIGINS` or is the server's own address. Requests without an `Origin`
  (curl, scripts, tests) are not affected.

A `403` from these checks carries the same CORS headers (`Access-Control-Allow-Origin`,
`Access-Control-Expose-Headers`, `Vary: Origin`) as any other answer **when the
request's `Origin` is one of the listed origins**, so a page on a listed origin can
read `details.reason`. An origin that is not listed gets no CORS headers on a
refusal (it learns nothing from it, which is what DNS-rebinding protection needs),
and a wrong `Host` is refused before CORS handles anything, preflights included.
A `403` for `reason: origin` is by definition for an unlisted origin, so it never
carries them.

Every response also carries `X-Frame-Options: DENY`, `Content-Security-Policy:
frame-ancestors 'none'` and `Referrer-Policy: no-referrer`, so other sites cannot
embed the app in a frame.

## 8. Retention, privacy and security

- **Where analyses are kept** is the operator's choice (see
  [section 9](#9-running-the-backend-locally)). Clients cannot tell which is in
  use, and need not; `GET /api/health` always reports the limits in force.
  - **A SQLite database** (what `python -m src.web` uses unless told otherwise)
    keeps the result, its findings and its report across restarts, with a history
    that `GET /api/results` lists. Defaults: the newest 1000 analyses, each for
    30 days.
  - **Files** (`BTLA_STORE_DIR`): one JSON file per analysis, with the same list
    and delete behaviour.
  - **Memory only** (plain `uvicorn src.web.main:app`, or
    `python -m src.web --in-memory`): everything is lost on restart. At most
    `limits.max_stored_results` (default 100) results are kept, each for
    `limits.result_ttl_seconds` (default 3600 s).
- An unknown, expired or deleted analysis makes `GET` and `DELETE` return
  `404 not_found`. Show a clear message such as "This analysis has expired.
  Please upload the log again."
- **The uploaded log itself is never stored**, only the result and report. The
  stored result holds the parsed log entries the API already returns (at most
  `limits.max_result_entries`, errors first); lines beyond that cap are not kept
  anywhere.
- **MAC addresses are masked by default** as `<MAC>` in results and reports. The
  upload can opt out with `redact=false` (the same as the CLI's `--no-redact`),
  for example to tell two devices apart; `redacted` in the result then says
  `false`. The uploaded file's **name** is always masked. What is stored is what
  the API returns, so a masked analysis is stored masked, and an analysis
  uploaded with `redact=false` is stored **with raw MAC addresses** in the
  database or files too. Delete such analyses when they are no longer needed.
- **Stored data is protected by file permissions only.** The database file is
  created readable by its owner only (mode 0600, in a folder created with mode
  0700, where the platform supports it). It is not encrypted: anyone who can read
  the owner's files can read it.
- **With `BTLA_AUTH_MODE=off` (the default) there is no authentication, and the history is global.** (Section 3.7 describes the optional accounts, which change this.) Before the history
  existed, a result could be read only by someone who knew its random 128-bit
  ID. `GET /api/results` now lists every stored analysis, so **anyone who can
  reach the API can see all of them, read any result or report, and delete any of
  them**. That is acceptable for a tool used on one's own computer, which is why
  the server listens on `127.0.0.1` only by default. Do not expose the backend to
  a network you do not trust without a gateway or authentication in front of it.
  `python -m src.web` refuses `--host` values that other computers can reach unless
  `--allow-remote` is added (and then prints a warning); and whichever way the
  server is started, it answers only requests whose `Host` it allows (section 7).
  Running behind a gateway or on a network is **not a supported, protected
  configuration**: there is still no login, no rate limit and no TLS.
- **With accounts on (`BTLA_AUTH_MODE=required`)** the history is per user and the API
  needs a session token, but this is a **foundation, not a hardened internet service**:
  there is still **no TLS** (a token sent over plain HTTP can be read by anyone on the
  path), only a **basic in-memory rate limit** on sign-in, registration and password reset (per
  process, per client address, see section 3.7) besides the per-account lockout and the
  upload limits, **no CSRF/cookie protection because cookies are not used**, **email delivery untested against real providers**, **no
  second factor**, and the SQLite file is **not encrypted**. An administrator cannot read
  other users' analyses through the API, but whoever controls the server and its database
  file can. Do not expose it to the internet without TLS and a reverse proxy you trust.
  Accounts can only be turned on together with the SQLite database, and a database used
  with accounts can no longer be opened by an older version of this program (back it up
  first).
- **Upgrading a database that accounts will use.** Stop **every** older copy of this program
  that uses the file before the first start with accounts. An older process that stays running
  does not know about `owner_id` and would keep serving the unscoped, ownerless history.
  The new schema is forward-only; back the file up first.
- **Retention is per user.** With accounts, the stored-analyses cap and lifetime
  (`limits.max_stored_results`, `limits.result_ttl_seconds`) apply to **each user**, so the
  database as a whole can hold up to users × that cap. Keep `BTLA_REGISTRATION=closed`
  (the default) unless you accept that anyone can create accounts, each with its own allowance.
- **What the server logs.** Failures are logged as the exception type and the
  place in the code, never the exception's message, so no log line, address or
  file name from an upload reaches the server's log. The raw upload is also kept
  out of the operating system's temporary files (the upload is held in memory, up
  to the size limit).
- **What masking does not cover.** Only MAC addresses written `AA:BB:CC:DD:EE:FF`,
  `AA-BB-CC-DD-EE-FF` or `AA_BB_CC_DD_EE_FF` (as in BlueZ's `dev_AA_BB_...` paths) are
  masked. Addresses without separators, device names, user names and host names in
  log lines are **not** masked: review a report before sharing it.
- **Treat all text from the API as untrusted.** Log messages come from uploaded
  files. Render them as plain text (for example `textContent`), never as HTML.

## 9. Running the backend locally

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m src.web                      # web app and API together
# open http://127.0.0.1:8000/?mode=live
```

By default analyses are saved in a SQLite database at
`~/.local/share/bluetooth-log-analyzer/analyses.db` (the folder is created
private to you), so they and the history survive restarts. `--in-memory` turns
saving off. Plain `uvicorn src.web.main:app` keeps results in memory unless
`BTLA_DB_PATH` (or `BTLA_STORE_DIR`) is set.

`python -m src.web` serves the `web/` folder at `/` and the API under `/api`
from one server, so they share one origin and no CORS setup is needed. It listens
on `127.0.0.1:8000` by default (`--host`, `--port`; `--api-only` skips the site). A `--host` that other
computers can reach is refused unless `--allow-remote` is added.
Everything under `/api` behaves exactly as documented in this file whether or not
the site is served. To run only the API: `uvicorn src.web.main:app --port 8000`.

Interactive OpenAPI documentation (generated from the code) is served at
`/docs`, and the machine-readable schema at `/openapi.json`.

Optional settings (environment variables):

| Variable | Default | Meaning |
|---|---|---|
| `BTLA_MAX_UPLOAD_BYTES` | `5242880` | Largest accepted upload |
| `BTLA_MAX_LINE_LENGTH` | `4096` | Longer lines are truncated |
| `BTLA_MAX_LINES` | `200000` | Uploads with more lines are rejected |
| `BTLA_UPLOAD_IDLE_TIMEOUT_SECONDS` | `30` | An upload is cancelled (`408 request_timeout`) if no data arrives for this long (1 to 3600) |
| `BTLA_UPLOAD_TOTAL_TIMEOUT_SECONDS` | `300` | An upload is cancelled if receiving its body takes longer than this (1 to 3600, not below the idle timeout) |
| `BTLA_MAX_CONCURRENT_UPLOADS` | `4` | Uploads handled at the same time (1 to 64); one more is refused with `503 busy` before its body is read |
| `BTLA_MAX_RESULT_ENTRIES` | `2000` | Log entries returned per result (1 to 50000) |
| `BTLA_DB_PATH` | none (`python -m src.web`: `~/.local/share/bluetooth-log-analyzer/analyses.db`) | SQLite database file for saved analyses and history |
| `BTLA_USER_QUOTA_BYTES` | `50MiB` | Database only. The most one user's stored analyses may count (a number of bytes, or a size such as `50MiB`; `0` = no limit). What counts is the stored text plus a fixed allowance per analysis and finding, not the size of the upload. A save past it is refused with `507 storage_full` (`details.scope` `user`) |
| `BTLA_STORAGE_BUDGET_BYTES` | `2GiB` | Database only. The same for all stored analyses together; `0` = off. Refused with `507 storage_full` (`server`) |
| `BTLA_MIN_FREE_DISK_BYTES` | `500MiB` | Database only. An analysis is refused (`507`, `disk`) if it would leave less free disk space than this where the database lives; `0` = off |
| `BTLA_STORE_MAX_ITEMS` | `100`; `1000` with a database | Analyses kept; the oldest are removed first |
| `BTLA_STORE_TTL_SECONDS` | `3600`; 30 days with a database | Analysis lifetime, up to 366 days |
| `BTLA_STORE_DIR` | none | Folder of JSON files to keep analyses in instead of a database (ignored when `BTLA_DB_PATH` is set) |
| `BTLA_RULES_FILE` | none | JSON rules file replacing the built-in rules |
| `BTLA_CORS_ORIGINS` | localhost dev origins | Allowed browser origins (`*` needs `BTLA_ALLOW_ANY_ORIGIN`) |
| `BTLA_ALLOW_ANY_ORIGIN` | none | Set to `yes` to allow `BTLA_CORS_ORIGINS=*` |
| `BTLA_ALLOWED_HOSTS` | `localhost,127.0.0.1,::1` | Host names the API answers to (`*` for any) |
| `BTLA_AUTH_MODE` | `off` | `required` turns on accounts and sign-in (needs `BTLA_DB_PATH`; see section 3.7) |
| `BTLA_REGISTRATION` | `closed` | `open` lets anyone create a plain `user` account; `closed` leaves that to administrators |
| `BTLA_SESSION_TTL_SECONDS` | `28800` | How long a sign-in lasts (300 to 30 days) |
| `BTLA_RESET_TTL_SECONDS` | `1800` | How long a password-reset code is valid (60 to 86400) |
| `BTLA_LOGIN_MAX_FAILURES` | `5` | Wrong passwords before an account is locked (3 to 100) |
| `BTLA_LOGIN_LOCKOUT_SECONDS` | `900` | How long a locked account stays locked (60 to 86400) |
| `BTLA_RATE_LIMIT_ATTEMPTS` | `10` | Sign-in, registration and password-reset calls one client address may make per window, each group counted separately (1 to 10000); accounts on only |
| `BTLA_RATE_LIMIT_WINDOW_SECONDS` | `60` | The length of that window (1 to 3600) |
| `BTLA_SMTP_HOST` | (none) | Mail server for password-reset emails. Unset: no email, resets answer `501 email_not_configured` |
| `BTLA_SMTP_PORT` | `587` / `465` / `25` | Mail server port; the default follows `BTLA_SMTP_SECURITY` (1 to 65535) |
| `BTLA_SMTP_SECURITY` | `starttls` | `starttls`, `ssl` or `none`; `none` is refused unless the host is `localhost`, `127.0.0.1` or `::1` |
| `BTLA_SMTP_USERNAME` | (none) | Mail account name; must be set together with `BTLA_SMTP_PASSWORD` |
| `BTLA_SMTP_PASSWORD` | (none) | Mail account password. Environment only; never printed, logged or returned |
| `BTLA_SMTP_FROM` | (none) | Sender address, a plain ASCII address up to 254 characters such as `noreply@example.com`; required with `BTLA_SMTP_HOST` |
| `BTLA_SMTP_TIMEOUT_SECONDS` | `10` | How long to wait for the mail server (1 to 60) |

## 10. Change policy

- **Compatible (no version change):** adding a field to a response; adding a new
  value to an open set (`category`, `rule`, warning `code`); adding an endpoint.
  Clients must ignore what they do not know.
- **Breaking (new major version, announced in advance):** removing or renaming a
  field or endpoint, changing a type or meaning, changing status codes or error
  `code` values. A breaking change would be served under a new path prefix
  (`/api/v2/...`) while `/api/...` keeps working for a transition period.
- Every change is recorded below **and communicated to PLANY before release**.

| Version | Date | Change |
|---|---|---|
| 1.0 | 2026-12-11 | First version of the contract (proposed, awaiting confirmation) |
| 1.0 | 2026-12-12 | **Draft revised before any client existed**, to match the frontend's proposal (`web/API_CONTRACT.md`): result object flattened (`summary.*` moved to the top level), `created_at` renamed `generated_at`, `source` is now the file name string with the upload facts in `upload`, `entries[]` with `entries_total` and `entries_truncated` added, optional `redact` upload field, `limits.max_result_entries` added to health, ports 8080 added to the default CORS origins. Not a breaking change for anyone: no client had been built against the earlier draft |
| 1.0 | 2026-12-12 | Compatible: built-in detection rules grew from 9 to 19 (new `rule` names appear in `findings`; `rule_count` in health changes; `controller_reset` no longer reports failed resets, which now come as `controller_reset_failed` with severity `ERROR`). Existing rule names, categories and field shapes are unchanged |
| 1.0 | 2026-12-13 | Compatible, no change to any endpoint or response: the operator can now keep results across restarts (`BTLA_STORE_DIR`, off by default), and `python -m src.web` serves the web app and the API from one server. `/api/...` behaviour is identical with or without the site |
| 1.0 | 2026-12-15 | **Security hardening, compatible for clients on this computer:** new error `403 forbidden` (`details.reason` `host` or `origin`) for a request whose `Host` is not allowed or a cross-site `POST`/`DELETE` from an unlisted origin (browser pages from the default CORS origins, and the app served by `python -m src.web`, are unaffected); `413 file_too_large` now also covers more than `BTLA_MAX_LINES` lines (`details.max_lines`); new `408 request_timeout` (`details.reason` `idle` or `total`, `details.timeout_seconds`) when an upload's body stalls for 30 s or takes over 300 s to arrive; new `503 busy` (`details.max_concurrent_uploads`, `Retry-After` header) when more than `BTLA_MAX_CONCURRENT_UPLOADS` uploads are in flight, so a client that uploads several logs at once must be ready to retry; new warning code `unredacted` when `redact=false`; MAC addresses in BlueZ's `dev_AA_BB_CC_DD_EE_FF` form are now masked; file names lose invisible and line-separator characters; `BTLA_CORS_ORIGINS=*` now needs `BTLA_ALLOW_ANY_ORIGIN=yes`; new settings `BTLA_ALLOWED_HOSTS`, `BTLA_MAX_LINES`, `BTLA_MAX_CONCURRENT_UPLOADS`, `BTLA_UPLOAD_IDLE_TIMEOUT_SECONDS`, `BTLA_UPLOAD_TOTAL_TIMEOUT_SECONDS`; `python -m src.web --host` refuses non-local addresses without `--allow-remote` |
| 1.0 | 2026-12-15 | Compatible (new endpoints only; no existing request or response changed): `GET /api/results` lists stored analyses (`limit` 1 to 200, `offset`, newest first, `{items, total, limit, offset}`), and `DELETE /api/results/{analysis_id}` removes one (`204`, or `404 not_found`). `DELETE` is now allowed by CORS. Analyses can be kept in a SQLite database that survives restarts (`BTLA_DB_PATH`; `python -m src.web` uses one by default), which also changes the retention defaults when a database is used (30 days, 1000 analyses). `limits.result_ttl_seconds` and `limits.max_stored_results` keep their names and integer type and report the values in force. **Security note:** the list makes every stored analysis visible to anyone who can reach the API, where before only holders of an ID could read one; see section 8 |
| 1.0 | 2026-12-16 | Compatible (additions only): `Retry-After` is now exposed to browser scripts (CORS `Access-Control-Expose-Headers`), so a page can read the `503 busy` retry delay; a `403 forbidden` for a wrong `Host` now carries the CORS headers when the request's `Origin` is a listed origin, so the page can read `details.reason` (it was unreadable before); unlisted origins still get none |
| 1.0 | 2026-12-17 | Compatible, **off by default** (`BTLA_AUTH_MODE=off` changes nothing for existing clients): optional accounts (section 3.7). New endpoints under `/api/auth/` and `/api/admin/` (`GET /api/auth/config` is always available); with `BTLA_AUTH_MODE=required` every other `/api/` endpoint needs `Authorization: Bearer <token>`, and analyses and history become per user. New error codes `unauthorized` (401), `invalid_credentials` (401), `conflict` (409), `invalid_token` (400) and `email_not_configured` (501); `403 forbidden` gains `details.reason` values `admin_required` and `registration_closed`; CORS now allows `PATCH` and the `Authorization` header; new settings `BTLA_AUTH_MODE`, `BTLA_REGISTRATION`, `BTLA_SESSION_TTL_SECONDS`, `BTLA_RESET_TTL_SECONDS`, `BTLA_LOGIN_MAX_FAILURES`, `BTLA_LOGIN_LOCKOUT_SECONDS`. The database schema moves to version 2 (forward-only) |
| 1.0 | 2026-12-18 | Compatible, accounts only: sign-in, registration and password-reset calls are rate limited per client address (section 3.7). New error code `rate_limited` (429, with `Retry-After`); new settings `BTLA_RATE_LIMIT_ATTEMPTS` and `BTLA_RATE_LIMIT_WINDOW_SECONDS`. `GET /api/auth/config` and `/api/health` are unchanged |
| 1.0 | 2026-12-19 | Compatible, no response changes: password-reset emails can now be delivered through an SMTP server configured with the new `BTLA_SMTP_*` settings (section 3.7, section 9). Without `BTLA_SMTP_HOST` nothing changes (`501 email_not_configured`). |
| 1.0 | 2026-12-23 | Compatible, no endpoint or field changed: one new built-in detection rule `page_timeout` (`rule_count` in health is now 20), and the `pairing_problem` rule also matches BlueZ's authentication timeout, rejection and `AuthenticationFailed` wording, so some existing logs report one more finding. Clients must already ignore unknown `rule` names. |
| 1.0 | 2026-12-23 | Compatible, no endpoint or field changed: three more built-in detection rules (`vendor_setup_failed`, `hci_malformed_data`, `scan_or_advertising_failed`; `rule_count` in health is now 23), and the `firmware_load_failure`, `usb_transport_error`, `pairing_problem` and `vendor_command_failed` rules match more kernel wording, so some existing logs report more findings. Clients must already ignore unknown `rule` names. |
| 1.0 | 2026-12-23 | Compatible, no endpoint or field changed: one new built-in detection rule `soc_setup_failed` for Qualcomm (QCA) and MediaTek setup failures (`rule_count` in health is now 24), and `firmware_load_failure` also matches MediaTek truncated-firmware and QCA missing-file wording, so some existing logs report more findings. Clients must already ignore unknown `rule` names. |
| 1.0 | 2026-12-27 | Compatible, additions only, database storage only: new error `507 storage_full` (`details.scope` `user`, `server` or `disk`) from `POST /api/analyze` when saving would pass a storage limit; new settings `BTLA_USER_QUOTA_BYTES` (default 50 MiB), `BTLA_STORAGE_BUDGET_BYTES` (2 GiB) and `BTLA_MIN_FREE_DISK_BYTES` (500 MiB), each switched off by `0`. A refused upload stores nothing and changes nothing. Clients must be ready for a 507 on upload |
| 1.0 | 2026-12-31 | Compatible, additions only: analysis results and the two sides of a comparison gain `kernel_version` (string or `null`); `warnings[].code` gains `kernel_version_unknown`, `same_kernel_version` and `candidate_kernel_older`; the Markdown report gains a Kernel row. Clients must ignore unknown warning codes and treat a missing `kernel_version` as `null` |

## 11. Open items to confirm

1. **Origins:** which origin(s) will the web app be served from? (Needed for CORS.)
2. **Limits:** is 5 MiB enough for your users' logs?
3. **Entry browsing:** `entries` is capped (default 2000, errors first). If the UI
   needs every line of very large logs, a paginated entries endpoint can be
   added as a compatible change.
4. **Retention:** with a database, analyses are kept 30 days (newest 1000). Is that
   enough for the history page, or should the defaults change?