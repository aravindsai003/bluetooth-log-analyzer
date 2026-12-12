"""The parts of the HTTP API contract that do not depend on a web framework.

``docs/api-contract.md`` documents these values, and a test fails if the
document and this module disagree. The FastAPI layer only *uses* them.
"""

from typing import Any, Dict, Optional

from src.config import Settings
from src.service import (
    CODE_EMPTY_FILE,
    CODE_FILE_TOO_LARGE,
    CODE_NOT_TEXT,
    SCHEMA_VERSION,
)

API_VERSION = SCHEMA_VERSION

CODE_MISSING_FILE = "missing_file"
CODE_INVALID_REQUEST = "invalid_request"
CODE_NOT_FOUND = "not_found"
CODE_METHOD_NOT_ALLOWED = "method_not_allowed"
CODE_INTERNAL_ERROR = "internal_error"

# Error code -> HTTP status.
ERROR_STATUS: Dict[str, int] = {
    CODE_MISSING_FILE: 400,
    CODE_INVALID_REQUEST: 400,
    CODE_EMPTY_FILE: 400,
    CODE_FILE_TOO_LARGE: 413,
    CODE_NOT_TEXT: 415,
    CODE_NOT_FOUND: 404,
    CODE_METHOD_NOT_ALLOWED: 405,
    CODE_INTERNAL_ERROR: 500,
}

# Fixed messages for errors that do not come from the service layer.
MESSAGE_MISSING_FILE = (
    "No log file was received. Send it as multipart/form-data in a field named 'file'."
)
MESSAGE_INVALID_REQUEST = "The request could not be understood."
MESSAGE_NOT_FOUND = "No analysis with this ID exists. It may have expired."
MESSAGE_ROUTE_NOT_FOUND = "No such endpoint."
MESSAGE_INVALID_REDACT = "The 'redact' field must be 'true' or 'false'."
MESSAGE_METHOD_NOT_ALLOWED = "This endpoint does not support that HTTP method."
MESSAGE_INTERNAL_ERROR = "An unexpected error occurred. The analysis was not completed."

ANALYZE_PATH = "/api/analyze"
HEALTH_PATH = "/api/health"
RESULT_PATH = "/api/results/{analysis_id}"
REPORT_PATH = "/api/results/{analysis_id}/report"

# Extra bytes allowed on top of the file limit for multipart framing
# (boundaries, part headers); the limit applies to the whole request body.
MULTIPART_OVERHEAD_BYTES = 64 * 1024


def parse_redact(value: Optional[str]) -> bool:
    """Read the optional ``redact`` form field.

    Absent means ``True`` (MAC addresses are masked by default). Only the
    words ``true`` and ``false`` are accepted, in any letter case.

    Raises:
        ValueError: For any other value.
    """
    if value is None:
        return True
    word = value.strip().lower()
    if word == "true":
        return True
    if word == "false":
        return False
    raise ValueError(MESSAGE_INVALID_REDACT)


def error_body(code: str, message: str, details: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Build the JSON error envelope. ``details`` is always present."""
    return {"error": {"code": code, "message": message, "details": details or {}}}


def health_body(settings: Settings, rule_count: int) -> Dict[str, Any]:
    """Build the ``GET /api/health`` response body."""
    return {
        "status": "ok",
        "version": API_VERSION,
        "rule_count": rule_count,
        "limits": {
            "max_upload_bytes": settings.max_upload_bytes,
            "max_line_length": settings.max_line_length,
            "max_result_entries": settings.max_result_entries,
            "max_stored_results": settings.store_max_items,
            "result_ttl_seconds": settings.store_ttl_seconds,
        },
    }
