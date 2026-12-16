"""The JSON examples quoted in docs/api-contract.md.

Every example is produced by running the real code, never typed by hand:

* the analysis result and the error bodies come from the service layer,
* the health body comes from ``src.contract``.

``tests/test_contract.py`` fails if the document and these values differ.
If you change the engine on purpose, regenerate the document's examples with::

    python -m tests.contract_examples

and paste each printed block over the matching one in the document (each
block is introduced by an ``<!-- example:NAME -->`` comment).
"""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict

from src.config import DB_DEFAULT_TTL_SECONDS, Settings
from src.contract import (
    CODE_BUSY,
    CODE_REQUEST_TIMEOUT,
    CODE_FORBIDDEN,
    CODE_INTERNAL_ERROR,
    CODE_INVALID_REQUEST,
    CODE_METHOD_NOT_ALLOWED,
    CODE_MISSING_FILE,
    CODE_NOT_FOUND,
    MESSAGE_BUSY,
    MESSAGE_TIMEOUT_IDLE,
    MESSAGE_FORBIDDEN_HOST,
    MESSAGE_INTERNAL_ERROR,
    MESSAGE_INVALID_LIMIT,
    MESSAGE_INVALID_REQUEST,
    MESSAGE_METHOD_NOT_ALLOWED,
    MESSAGE_MISSING_FILE,
    MESSAGE_NOT_FOUND,
    error_body,
    health_body,
    list_body,
)
from src.detectors import DEFAULT_RULES
from src.service import UploadError, analyze_upload
from src.storage.base import ResultPage, listed_from_record

ROOT = Path(__file__).resolve().parent.parent
DOC_PATH = ROOT / "docs" / "api-contract.md"
EXAMPLE_ID = "0123456789abcdef0123456789abcdef"
EXAMPLE_TIME = datetime(2026, 12, 11, 5, 30, 0, tzinfo=timezone.utc)
EXAMPLE_LOG = ROOT / "sample_logs" / "dmesg_sample.log"
EARLIER_ID = "fedcba9876543210fedcba9876543210"
EARLIER_LOG = ROOT / "sample_logs" / "journal_json_sample.log"


def _upload_error(data: bytes) -> dict:
    try:
        analyze_upload(data, "example.log", Settings())
    except UploadError as error:
        return error_body(error.code, error.message, error.details)
    raise AssertionError("the example upload was unexpectedly accepted")


def example_objects() -> Dict[str, dict]:
    """Return ``{example name: JSON object}`` for every documented example."""
    settings = Settings()
    record = analyze_upload(
        EXAMPLE_LOG.read_bytes(),
        "dmesg_sample.log",
        settings=settings,
        now=EXAMPLE_TIME,
        analysis_id=EXAMPLE_ID,
    )
    earlier_time = EXAMPLE_TIME - timedelta(hours=26)
    earlier = analyze_upload(
        EARLIER_LOG.read_bytes(),
        "journal_json_sample.log",
        settings=settings,
        now=earlier_time,
        analysis_id=EARLIER_ID,
    )
    history = ResultPage(
        items=[  # newest first; kept 30 days, the retention default with a database
            listed_from_record(record, EXAMPLE_TIME.timestamp(), DB_DEFAULT_TTL_SECONDS),
            listed_from_record(earlier, earlier_time.timestamp(), DB_DEFAULT_TTL_SECONDS),
        ],
        total=2,
    )
    return {
        "health": health_body(settings, len(DEFAULT_RULES)),
        "analyze-response": record.result,
        "list-response": list_body(history, limit=50, offset=0),
        "error-invalid-limit": error_body(
            CODE_INVALID_REQUEST, MESSAGE_INVALID_LIMIT, {"field": "limit"}
        ),
        "error-missing-file": error_body(CODE_MISSING_FILE, MESSAGE_MISSING_FILE),
        "error-empty-file": _upload_error(b""),
        "error-file-too-large": _upload_error(b"x" * (settings.max_upload_bytes + 1)),
        "error-unsupported-content": _upload_error(b"\x00\x01\x02 binary"),
        "error-invalid-request": error_body(CODE_INVALID_REQUEST, MESSAGE_INVALID_REQUEST),
        "error-not-found": error_body(CODE_NOT_FOUND, MESSAGE_NOT_FOUND),
        "error-method-not-allowed": error_body(
            CODE_METHOD_NOT_ALLOWED, MESSAGE_METHOD_NOT_ALLOWED
        ),
        "error-forbidden": error_body(CODE_FORBIDDEN, MESSAGE_FORBIDDEN_HOST, {"reason": "host"}),
        "error-internal": error_body(CODE_INTERNAL_ERROR, MESSAGE_INTERNAL_ERROR),
        "error-busy": error_body(CODE_BUSY, MESSAGE_BUSY, {"max_concurrent_uploads": 4}),
        "error-request-timeout": error_body(
            CODE_REQUEST_TIMEOUT,
            MESSAGE_TIMEOUT_IDLE.format(seconds=30),
            {"reason": "idle", "timeout_seconds": 30},
        ),
    }


def render_examples() -> Dict[str, str]:
    """Return the examples as pretty-printed JSON text, ready for the document."""
    return {
        name: json.dumps(obj, indent=2, ensure_ascii=False)
        for name, obj in example_objects().items()
    }


def rules_table() -> str:
    """Markdown table of the built-in rules (real data from the code)."""
    rows = ["| Rule id | Category | Severity | Title |", "|---|---|---|---|"]
    for rule in DEFAULT_RULES:
        rows.append(
            f"| `{rule.name}` | `{rule.category}` | {rule.severity.value} | {rule.title} |"
        )
    return "\n".join(rows)


if __name__ == "__main__":
    for example_name, text in render_examples().items():
        print(f"<!-- example:{example_name} -->")
        print("```json")
        print(text)
        print("```")
        print()
