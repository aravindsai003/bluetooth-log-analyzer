# API contract

The single source of truth for the HTTP API this frontend calls is
**[`docs/api-contract.md`](../docs/api-contract.md)** in the repository root,
owned by the backend. This file used to hold the frontend's own proposal; it was
adopted into that document and is intentionally no longer duplicated here.

Contract changes the frontend needs must be requested from the backend owner
with the reason (see the change policy in `docs/api-contract.md`), never worked
around in `web/`.

Frontend-specific notes:

- Only `api.js` talks to the backend. It reads `GET /api/health` for
  `limits.max_upload_bytes` (client-side size check; falls back to 5,242,880
  bytes if health is unavailable).
- `POST /api/analyze` returns the complete result, so the frontend does not make
  a second request for it. `GET /api/results/{id}` is used only to reopen the
  last analysis after a reload.
- Unknown response fields are ignored; fields the UI needs and that are missing
  (`total_entries`, `severity_counts`, `findings`, `entries`) produce an
  "unexpected response" error instead of partial numbers.
