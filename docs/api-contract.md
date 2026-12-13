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
| GET | `/api/results/{analysis_id}` | Fetch a stored result | 200 |
| GET | `/api/results/{analysis_id}/report` | Download the Markdown report | 200 |

### 3.1 `GET /api/health`

No parameters. Returns `200`:

<!-- example:health -->
```json
{
  "status": "ok",
  "version": "1.0",
  "rule_count": 19,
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
Codes in v1.0: `truncated_lines`, `unrecognised_lines`, `invalid_utf8`.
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
| 400 | `invalid_request` | Malformed request (for example broken multipart) | `{}` |
| 404 | `not_found` | Unknown ID, malformed ID, expired result, or unknown endpoint | `{}` |
| 405 | `method_not_allowed` | Wrong HTTP method for the endpoint | `{}` |
| 413 | `file_too_large` | Upload exceeds the limit | `max_bytes`, `received_bytes` (when known) |
| 415 | `unsupported_file_content` | File is binary or not UTF-8 text | `{}` |
| 500 | `internal_error` | Unexpected backend failure (details are logged, not returned) | `{}` |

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
| File name / extension | Not restricted. The name is only displayed; it is sanitised (directories and control characters removed, MAC addresses masked, at most 255 characters) |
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
methods: `GET`, `POST`, `OPTIONS`. The response headers `Location` and
`Content-Disposition` are exposed to browser scripts. Credentials (cookies) are
not used.

## 8. Retention, privacy and security

- **Retention:** at most `limits.max_stored_results` (default 100) results are
  kept, each for `limits.result_ttl_seconds` (default 3600 s). By default they
  live **in memory only**, so a backend restart also loses them. If the operator
  sets `BTLA_STORE_DIR` to a folder, results are kept in files there and survive
  a restart; the limits above still apply. Either way, an unknown or expired
  result makes `GET` return `404 not_found`. Show a clear message such as "This
  analysis has expired. Please upload the log again." Clients cannot tell which
  storage is in use, and need not.
- **The uploaded log itself is never stored**, only the result and report. With
  `BTLA_STORE_DIR` set, those are written exactly as the API serves them (so
  masked unless the upload said `redact=false`), to files readable by the owner
  only.
- **MAC addresses are masked by default** as `<MAC>` in results and reports. The
  upload can opt out with `redact=false` (the same as the CLI's `--no-redact`),
  for example to tell two devices apart; `redacted` in the result then says
  `false`. The uploaded file's **name** is always masked. Raw MAC addresses are
  only ever returned to whoever holds the result's ID, so treat such results as
  sensitive.
- **No authentication in v1.0.** Anyone who can reach the API can upload and can
  read a result if they know its random 128-bit ID. Do not expose the backend to
  the public internet without a gateway or authentication in front of it.
- **Treat all text from the API as untrusted.** Log messages come from uploaded
  files. Render them as plain text (for example `textContent`), never as HTML.

## 9. Running the backend locally

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m src.web                      # web app and API together
# open http://127.0.0.1:8000/?mode=live
```

`python -m src.web` serves the `web/` folder at `/` and the API under `/api`
from one server, so they share one origin and no CORS setup is needed. It listens
on `127.0.0.1:8000` by default (`--host`, `--port`; `--api-only` skips the site).
Everything under `/api` behaves exactly as documented in this file whether or not
the site is served. To run only the API: `uvicorn src.web.main:app --port 8000`.

Interactive OpenAPI documentation (generated from the code) is served at
`/docs`, and the machine-readable schema at `/openapi.json`.

Optional settings (environment variables):

| Variable | Default | Meaning |
|---|---|---|
| `BTLA_MAX_UPLOAD_BYTES` | `5242880` | Largest accepted upload |
| `BTLA_MAX_LINE_LENGTH` | `4096` | Longer lines are truncated |
| `BTLA_MAX_RESULT_ENTRIES` | `2000` | Log entries returned per result (1 to 50000) |
| `BTLA_STORE_MAX_ITEMS` | `100` | Results kept (in memory, or in `BTLA_STORE_DIR`) |
| `BTLA_STORE_TTL_SECONDS` | `3600` | Result lifetime |
| `BTLA_STORE_DIR` | none | Folder to keep results in so they survive a restart (default: memory only) |
| `BTLA_RULES_FILE` | none | JSON rules file replacing the built-in rules |
| `BTLA_CORS_ORIGINS` | localhost dev origins | Allowed browser origins |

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

## 11. Open items to confirm

1. **Origins:** which origin(s) will the web app be served from? (Needed for CORS.)
2. **Limits:** is 5 MiB enough for your users' logs?
3. **Entry browsing:** `entries` is capped (default 2000, errors first). If the UI
   needs every line of very large logs, a paginated entries endpoint can be
   added as a compatible change.
4. **Persistence:** results last one hour and, by default, vanish on a restart.
   Set `BTLA_STORE_DIR` to keep them across restarts. Is that enough, or is a
   longer retention or a database needed?
