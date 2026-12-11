# API contract: PROPOSED (v1 draft, not yet confirmed by Account 1)

This is the contract the frontend is written against. **Nothing here is
implemented by the backend today** (repository commit `f22163a` is a CLI and
library with no HTTP server). Until Account 1 confirms or changes it, the
frontend runs on clearly labelled mock data (`mock/`), and `web/dev/contract_stub.py`
provides a throw-away reference implementation for testing the live code path.

Each field is tagged:

- **EXISTS**: produced today by `src/report.py::render_json()`; the frontend relies on it as is.
- **REQUESTED**: does not exist yet; needed for a feature in the spec. The frontend degrades gracefully when it is missing (see "Fallbacks").

## Conventions

- Base URL is configurable in the frontend (Settings, or `?api=http://host:port`). Empty = same origin.
- JSON responses use `Content-Type: application/json`; the report uses `text/markdown`.
- Error responses: any non-2xx status. Preferred body `{"error": {"code": "<slug>", "message": "<human text>"}}`. The frontend also copes with `{"message": ...}`, `{"detail": ...}` and plain text, and always shows the HTTP status.
- CORS: if the backend is served from a different origin than `web/`, it must send `Access-Control-Allow-Origin` (and answer `OPTIONS` for `POST /api/analyze`). Serving `web/` from the backend avoids this.

## Endpoints

### `GET /api/health`
`200 {"status": "ok"}`. Anything else is shown as "backend unreachable / unexpected response".

### `POST /api/analyze`
`multipart/form-data`:

| field | required | meaning |
|---|---|---|
| `file` | yes | the log file (`.log .txt .json .jsonl .out`; the frontend pre-checks type, non-empty, ≤ 10 MB) |
| `redact` | no | `"true"` (default) or `"false"`; maps to `--no-redact` |

Success: `200` (or `201`) `{"analysis_id": "<string>", "status": "complete"}`.
The frontend currently treats analysis as synchronous: once it has an `analysis_id` it immediately calls `GET /api/results/{id}`.
Suggested errors: `400` missing/empty file, `413` too large, `415` not multipart, `422` unreadable log, `500` analyzer failure.

> Open question for Account 1: is analysis synchronous (assumed), or should the frontend poll a `status` field (`queued|running|complete|failed`) on the results endpoint? Live collection (`--journal`, `--dmesg`) is intentionally **not** exposed; it should stay CLI-only.

### `GET /api/results/{analysis_id}`
`200` with the document below, `404` if unknown.

```jsonc
{
  "schema_version": 1,                       // REQUESTED
  "analysis_id": "a1b2c3d4e5f6",            // REQUESTED
  "source": "dmesg_sample.log",             // EXISTS
  "generated_at": "2026-12-11T05:36:32",    // EXISTS (local time, no zone)
  "redacted": true,                         // EXISTS
  "total_entries": 12,                      // EXISTS  (required by the frontend)
  "time_span": { "first": "3.512345", "last": "25.000001" },   // EXISTS (raw text)
  "severity_counts": { "ERROR": 3, "WARNING": 2, "INFO": 7 },  // EXISTS  (required)
  "sources": { "Bluetooth": 11, "NET": 1 },                    // EXISTS
  "findings": [                                                // EXISTS  (required array)
    {
      "rule": "hci_command_timeout",
      "title": "HCI command timeout",
      "category": "hci",
      "severity": "ERROR",
      "count": 1,
      "advice": "The controller stopped answering HCI commands. ...",
      "first_seen": { "timestamp": "12.883301", "source": "Bluetooth", "message": "hci0: command 0x0c03 tx timeout" },
      "last_seen":  { "timestamp": "12.883301", "source": "Bluetooth", "message": "hci0: command 0x0c03 tx timeout" }  // REQUESTED
    }
  ],
  "top_problems": [ { "message": "hci0: command <HEX> tx timeout", "severity": "ERROR", "count": 1 } ],  // EXISTS
  "first_errors": [ { "timestamp": "...", "source": "...", "message": "..." } ],                          // EXISTS
  "entries": [                                                 // REQUESTED
    {
      "timestamp": "2025-12-10T01:21:00+0000",   // text exactly as logged (or null)
      "source": "bluetoothd",                    // or null
      "message": "…",                            // MAC addresses masked when redacted=true
      "severity": "ERROR",                       // ERROR | WARNING | INFO
      "rules": ["connection_refused"]            // names of findings[].rule this entry matched ([] if none)
    }
  ]
}
```

Notes for the backend:
- `findings[].category` is free-form lowercase slug; the frontend shows any value (known slugs get friendly names, others are prettified), so new rule categories need no frontend change.
- Redaction must apply to **every** text field returned, as `render_json` does today (`entries[].message`, `findings[].*_seen.message`, `top_problems[].message`, `source`).
- Large logs: if `entries` is capped, add `"entries_truncated": true` and `"entries_total": N` (REQUESTED, optional). The frontend does not use these yet; it shows what it receives.
- Timestamps: the analyzer keeps them as logged. The timeline chart only works for absolute ISO-8601 timestamps (e.g. `journalctl -o json`, `short-iso`). dmesg uptime (`3.512345`) and syslog-style (`Dec 09 06:40:01`) timestamps are not plotted. Adding an optional `entries[].time_iso` (UTC) would make the timeline work for every format (REQUESTED, optional; not yet read by the frontend).

### `GET /api/results/{analysis_id}/report`
`200 text/markdown` containing the output of `render_report()`; `404` if unknown. The frontend shows it verbatim in a monospace block and offers it as a `.md` download. (It does not render Markdown, to avoid a dependency and any HTML-injection risk.)

## Fallbacks when REQUESTED fields are missing

| Missing | Frontend behaviour |
|---|---|
| `entries` | Log-entries view shows only `first_errors` (all ERROR) with a visible "Partial data" notice; category filter disabled; "errors and warnings by source" and timeline charts say they are unavailable. Dashboard counts, diagnostics, severity and category charts and the report are unaffected. |
| `findings[].last_seen` | "Last seen" row omitted. |
| `entries[].rules` | Entries have no category; category filter disabled. |
| `analysis_id` / `schema_version` | Not required; the id from `POST /api/analyze` is used. |

## Fields the frontend requires
`total_entries` (number), `severity_counts` (object), `findings` (array). If any is absent the frontend shows "Unexpected response from backend" and **does not render partial numbers**.

## Mapping to the existing Python code

| JSON | Source |
|---|---|
| `severity_counts`, `sources`, `total_entries`, `time_span`, `top_problems` | `src/stats.py::Summary` |
| `findings[]` | `src/detectors.py::Finding` / `Rule` (`last_seen` = `Finding.last`) |
| `entries[]` | `src/parser.py::LogEntry` (+ rule names from `Finding.entries`) |
| report text | `src/report.py::render_report()` |
