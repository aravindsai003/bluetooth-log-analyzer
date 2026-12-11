#!/usr/bin/env python3
"""REFERENCE STUB of the PROPOSED API contract (web/API_CONTRACT.md).

THIS IS NOT THE REAL BACKEND. It exists so the frontend's live-mode code path
(multipart upload, error handling, report download) can be exercised before
Account 1 ships an API. It wraps the existing analyzer library read-only and
adds the fields the frontend has requested (analysis_id, schema_version,
entries, findings[].last_seen). Passing tests against this stub does NOT prove
integration with Account 1's backend.

Usage (from the repository root):
    python3 web/dev/contract_stub.py                # http://127.0.0.1:8000
    python3 web/dev/contract_stub.py --port 8001 --cors

It also serves web/ statically, so http://127.0.0.1:8000/ is same-origin.
Standard library only; the analyzer is imported from the repository root.
"""

import argparse
import email
import email.policy
import json
import mimetypes
import os
import sys
import uuid
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

WEB_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(os.environ.get("BLA_REPO", WEB_DIR.parent)).resolve()
sys.path.insert(0, str(REPO_ROOT))

from src.analyzer import analyze_entries  # noqa: E402
from src.parser import parse_lines  # noqa: E402
from src.privacy import redact_macs  # noqa: E402
from src.report import render_json, render_report  # noqa: E402

MAX_BYTES = 10 * 1024 * 1024
ANALYSES = {}  # analysis_id -> {"json": dict, "report": str}


def analyze_bytes(raw: bytes, name: str, redact: bool) -> str:
    text = raw.decode("utf-8", errors="replace")
    result = analyze_entries(parse_lines(text.splitlines()))
    now = datetime.now()
    doc = json.loads(
        render_json(result.entries, result.findings, result.summary, source_name=name, redact=redact, generated_at=now)
    )
    mask = redact_macs if redact else (lambda s: s)
    analysis_id = uuid.uuid4().hex[:12]
    doc["schema_version"] = 1
    doc["analysis_id"] = analysis_id
    doc["entries"] = [
        {
            "timestamp": e.timestamp,
            "source": e.source,
            "message": mask(e.message),
            "severity": e.severity.value,
            "rules": [f.rule.name for f in result.findings if any(x is e for x in f.entries)],
        }
        for e in result.entries
    ]
    for item, finding in zip(doc["findings"], result.findings):
        item["last_seen"] = {
            "timestamp": finding.last.timestamp,
            "source": finding.last.source,
            "message": mask(finding.last.message),
        }
    report = render_report(
        result.entries, result.findings, result.summary, source_name=name, redact=redact, generated_at=now
    )
    ANALYSES[analysis_id] = {"json": doc, "report": report}
    return analysis_id


class Handler(BaseHTTPRequestHandler):
    server_version = "ContractStub/0.1"
    cors = False

    def _send(self, status, body: bytes, ctype="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if self.cors:
            self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status, payload):
        self._send(status, json.dumps(payload).encode("utf-8"))

    def _error(self, status, code, message):
        self._json(status, {"error": {"code": code, "message": message}})

    def do_OPTIONS(self):  # CORS preflight
        self.send_response(204)
        if self.cors:
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self):
        path = unquote(urlparse(self.path).path)
        if path == "/api/health":
            return self._json(200, {"status": "ok"})
        if path.startswith("/api/results/"):
            parts = path[len("/api/results/"):].split("/")
            entry = ANALYSES.get(parts[0])
            if entry is None:
                return self._error(404, "not_found", f"No analysis with id {parts[0]!r}.")
            if len(parts) == 1:
                return self._json(200, entry["json"])
            if len(parts) == 2 and parts[1] == "report":
                return self._send(200, entry["report"].encode("utf-8"), "text/markdown; charset=utf-8")
            return self._error(404, "not_found", "Unknown results sub-resource.")
        if path.startswith("/api/"):
            return self._error(404, "not_found", "Unknown endpoint.")
        return self._static(path)

    def do_POST(self):
        path = unquote(urlparse(self.path).path)
        if path != "/api/analyze":
            return self._error(404, "not_found", "Unknown endpoint.")
        ctype = self.headers.get("Content-Type", "")
        if not ctype.startswith("multipart/form-data"):
            return self._error(415, "unsupported_media_type", "Send multipart/form-data with a 'file' field.")
        length = int(self.headers.get("Content-Length", "0"))
        if length > MAX_BYTES + 4096:
            return self._error(413, "file_too_large", f"The limit is {MAX_BYTES} bytes.")
        body = self.rfile.read(length)
        message = email.message_from_bytes(
            b"Content-Type: " + ctype.encode() + b"\r\nMIME-Version: 1.0\r\n\r\n" + body,
            policy=email.policy.HTTP,
        )
        file_part, redact = None, True
        for part in message.iter_parts():
            field = part.get_param("name", header="content-disposition")
            if field == "file":
                file_part = part
            elif field == "redact":
                redact = part.get_content().strip().lower() != "false"
        if file_part is None:
            return self._error(400, "missing_file", "The 'file' field is required.")
        data = file_part.get_payload(decode=True) or b""
        if not data.strip():
            return self._error(400, "empty_file", "The uploaded file is empty.")
        if len(data) > MAX_BYTES:
            return self._error(413, "file_too_large", f"The limit is {MAX_BYTES} bytes.")
        name = os.path.basename(file_part.get_filename() or "upload.log")
        analysis_id = analyze_bytes(data, name, redact)
        return self._json(200, {"analysis_id": analysis_id, "status": "complete"})

    def _static(self, path):
        rel = "index.html" if path in ("", "/") else path.lstrip("/")
        target = (WEB_DIR / rel).resolve()
        if WEB_DIR not in target.parents and target != WEB_DIR:
            return self._error(403, "forbidden", "Outside web root.")
        if not target.is_file():
            return self._error(404, "not_found", "No such file.")
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if target.suffix == ".js":
            ctype = "text/javascript"
        self._send(200, target.read_bytes(), ctype)

    def log_message(self, fmt, *args):
        if os.environ.get("STUB_QUIET") != "1":
            super().log_message(fmt, *args)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--cors", action="store_true", help="send Access-Control-Allow-Origin: *")
    args = parser.parse_args()
    Handler.cors = args.cors
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"CONTRACT STUB (not the real backend) on http://{args.host}:{args.port}  repo={REPO_ROOT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
