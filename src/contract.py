"""The parts of the HTTP API contract that do not depend on a web framework.

``docs/api-contract.md`` documents these values, and a test fails if the
document and this module disagree. The FastAPI layer only *uses* them.
"""

import re
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlencode

from src.compare import comparison_filename
from src.config import Settings
from src.service import (
    CODE_EMPTY_FILE,
    CODE_FILE_TOO_LARGE,
    CODE_NOT_TEXT,
    REPORT_URL_TEMPLATE,
    SCHEMA_VERSION,
)
from src.storage.base import ListedAnalysis, ResultPage

API_VERSION = SCHEMA_VERSION

CODE_MISSING_FILE = "missing_file"
CODE_INVALID_REQUEST = "invalid_request"
CODE_NOT_FOUND = "not_found"
CODE_METHOD_NOT_ALLOWED = "method_not_allowed"
CODE_INTERNAL_ERROR = "internal_error"
CODE_FORBIDDEN = "forbidden"
CODE_BUSY = "busy"
CODE_REQUEST_TIMEOUT = "request_timeout"
CODE_UNAUTHORIZED = "unauthorized"
CODE_INVALID_CREDENTIALS = "invalid_credentials"
CODE_CONFLICT = "conflict"
CODE_INVALID_TOKEN = "invalid_token"
CODE_EMAIL_NOT_CONFIGURED = "email_not_configured"
CODE_RATE_LIMITED = "rate_limited"
CODE_STORAGE_FULL = "storage_full"

# Error code -> HTTP status.
ERROR_STATUS: Dict[str, int] = {
    CODE_MISSING_FILE: 400,
    CODE_INVALID_REQUEST: 400,
    CODE_EMPTY_FILE: 400,
    CODE_FILE_TOO_LARGE: 413,
    CODE_NOT_TEXT: 415,
    CODE_NOT_FOUND: 404,
    CODE_METHOD_NOT_ALLOWED: 405,
    CODE_FORBIDDEN: 403,
    CODE_INTERNAL_ERROR: 500,
    CODE_BUSY: 503,
    CODE_REQUEST_TIMEOUT: 408,
    CODE_UNAUTHORIZED: 401,
    CODE_INVALID_CREDENTIALS: 401,
    CODE_CONFLICT: 409,
    CODE_INVALID_TOKEN: 400,
    CODE_EMAIL_NOT_CONFIGURED: 501,
    CODE_RATE_LIMITED: 429,
    CODE_STORAGE_FULL: 507,
}

# Accounts (only mounted when BTLA_AUTH_MODE=required, except the public config endpoint).
AUTH_CONFIG_PATH = "/api/auth/config"
AUTH_LOGIN_PATH = "/api/auth/login"
AUTH_LOGOUT_PATH = "/api/auth/logout"
AUTH_ME_PATH = "/api/auth/me"
AUTH_REGISTER_PATH = "/api/auth/register"
AUTH_CHANGE_PASSWORD_PATH = "/api/auth/change-password"
AUTH_RESET_REQUEST_PATH = "/api/auth/password-reset/request"
AUTH_RESET_CONFIRM_PATH = "/api/auth/password-reset/confirm"
ADMIN_USERS_PATH = "/api/admin/users"
ADMIN_USER_PATH = "/api/admin/users/{user_id}"
ADMIN_METRICS_PATH = "/api/admin/metrics"


# Fixed messages for errors that do not come from the service layer.
MESSAGE_MISSING_FILE = (
    "No log file was received. Send it as multipart/form-data in a field named 'file'."
)
MESSAGE_INVALID_REQUEST = "The request could not be understood."
MESSAGE_NOT_FOUND = "No analysis with this ID exists. It may have expired."
MESSAGE_ROUTE_NOT_FOUND = "No such endpoint."
MESSAGE_COMPARE_MISSING = "The '{field}' parameter is required: give the ID of an analysis."
MESSAGE_COMPARE_INVALID_ID = "The '{field}' parameter must be an analysis ID (32 lowercase hex characters)."
MESSAGE_COMPARE_SAME = "Choose two different analyses: the baseline and the candidate are the same."
MESSAGE_COMPARE_NOT_FOUND = "No analysis with the ID in '{field}' exists. It may have expired."
MESSAGE_INVALID_REDACT = "The 'redact' field must be 'true' or 'false'."
MESSAGE_METHOD_NOT_ALLOWED = "This endpoint does not support that HTTP method."
MESSAGE_INTERNAL_ERROR = "An unexpected error occurred. The analysis was not completed."
# The two reasons an upload can time out; the number is the configured limit, never client input.
MESSAGE_TIMEOUT_IDLE = "The upload was cancelled because no data arrived for {seconds} seconds."
MESSAGE_TIMEOUT_TOTAL = "The upload was cancelled because it took longer than {seconds} seconds."
MESSAGE_USER_NOT_FOUND = "No user with this ID exists."
MESSAGE_UNAUTHORIZED = "Sign in to use this endpoint."
MESSAGE_INVALID_CREDENTIALS = "The email or password is wrong."
MESSAGE_CONFLICT_EMAIL = "An account with that email already exists."
MESSAGE_CONFLICT_LAST_ADMIN = "This would leave the server without an active administrator."
MESSAGE_INVALID_TOKEN = "The reset code is invalid or has expired."
MESSAGE_EMAIL_NOT_CONFIGURED = "Password reset by email is not set up on this server."
MESSAGE_FORBIDDEN_ADMIN = "This action needs an administrator account."
MESSAGE_FORBIDDEN_REGISTRATION = "Registration is closed. Ask an administrator for an account."
MESSAGE_RATE_LIMITED = "Too many attempts. Please wait a moment and try again."
MESSAGE_STORAGE_FULL = {
    "user": "Your stored analyses use your whole storage allowance. Delete some analyses and try again.",
    "server": "The server's analysis storage is full. Try again later, or ask the administrator.",
    "disk": "The server is low on disk space, so this analysis was not saved. "
            "Try again later, or ask the administrator.",
}
MESSAGE_BUSY = "The server is analysing other uploads right now. Please try again in a few seconds."
# Fixed texts: they never repeat what the client sent (no header values are echoed back).
MESSAGE_FORBIDDEN_HOST = (
    "This request was refused because its Host is not one this server answers to. "
    "Open the app through localhost, or list the name in BTLA_ALLOWED_HOSTS."
)
MESSAGE_FORBIDDEN_ORIGIN = (
    "This request was refused because it comes from a web page that is not allowed "
    "to change data here. List its origin in BTLA_CORS_ORIGINS to allow it."
)

ANALYZE_PATH = "/api/analyze"
HEALTH_PATH = "/api/health"
LIST_PATH = "/api/results"

# Endpoints a client may call without a session when accounts are required.
PUBLIC_PATHS = frozenset({
    HEALTH_PATH, AUTH_CONFIG_PATH, AUTH_LOGIN_PATH, AUTH_REGISTER_PATH,
    AUTH_RESET_REQUEST_PATH, AUTH_RESET_CONFIRM_PATH,
})
RESULT_PATH = "/api/results/{analysis_id}"
REPORT_PATH = "/api/results/{analysis_id}/report"
COMPARE_PATH = "/api/compare"
COMPARE_REPORT_PATH = "/api/compare/report"

# Extra bytes allowed on top of the file limit for multipart framing
# (boundaries, part headers); the limit applies to the whole request body.
MULTIPART_OVERHEAD_BYTES = 64 * 1024


# The history list: page size bounds (``limit`` 1..200, default 50).
DEFAULT_LIMIT = 50
MAX_LIMIT = 200
MESSAGE_INVALID_LIMIT = f"The 'limit' parameter must be a whole number from 1 to {MAX_LIMIT}."
MESSAGE_INVALID_OFFSET = "The 'offset' parameter must be a whole number, 0 or more."

_DIGITS_RE = re.compile(r"[0-9]{1,9}\Z")


class PaginationError(ValueError):
    """A ``limit`` or ``offset`` query parameter is not acceptable.

    Attributes:
        field: The name of the offending parameter (``"limit"`` or ``"offset"``).
    """

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field


def parse_pagination(limit: Optional[str], offset: Optional[str]) -> Tuple[int, int]:
    """Read the ``limit`` and ``offset`` query parameters of the history list.

    Absent means the default (``limit`` 50, ``offset`` 0). Only plain decimal
    digits are accepted: no sign, spaces, decimals or exponents.

    Raises:
        PaginationError: For a value that is not a whole number in range.
    """
    limit_value = DEFAULT_LIMIT
    if limit is not None:
        if not _DIGITS_RE.match(limit) or not 1 <= int(limit) <= MAX_LIMIT:
            raise PaginationError("limit", MESSAGE_INVALID_LIMIT)
        limit_value = int(limit)
    offset_value = 0
    if offset is not None:
        if not _DIGITS_RE.match(offset):
            raise PaginationError("offset", MESSAGE_INVALID_OFFSET)
        offset_value = int(offset)
    return limit_value, offset_value


def list_item_body(item: ListedAnalysis) -> Dict[str, Any]:
    """One entry of ``GET /api/results``; the field order is part of the contract."""
    return {
        "analysis_id": item.analysis_id,
        "source": item.source,
        "generated_at": item.generated_at,
        "expires_at": item.expires_at,
        "redacted": item.redacted,
        "total_entries": item.total_entries,
        "severity_counts": dict(item.severity_counts),
        "finding_count": item.finding_count,
        "report": {
            "available": True,
            "filename": item.report_filename,
            "url": REPORT_URL_TEMPLATE.format(analysis_id=item.analysis_id),
        },
    }


def list_body(page: ResultPage, limit: int, offset: int) -> Dict[str, Any]:
    """Build the ``GET /api/results`` response body."""
    return {
        "items": [list_item_body(item) for item in page.items],
        "total": page.total,
        "limit": limit,
        "offset": offset,
    }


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


def compare_report_link(
    baseline_id: str, candidate_id: str, baseline_label: str, candidate_label: str
) -> Dict[str, Any]:
    """The ``report`` block of a comparison: how to download the same comparison as Markdown."""
    query = urlencode({
        "baseline": baseline_id,
        "candidate": candidate_id,
        "baseline_label": baseline_label,
        "candidate_label": candidate_label,
    })
    return {
        "available": True,
        "filename": comparison_filename(baseline_id, candidate_id),
        "url": f"{COMPARE_REPORT_PATH}?{query}",
    }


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
