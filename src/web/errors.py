"""Map failures to the API's error envelope (pure functions, no framework)."""

from typing import Any, Dict, Iterable, Tuple

from src.contract import (
    CODE_INTERNAL_ERROR,
    CODE_INVALID_REQUEST,
    CODE_METHOD_NOT_ALLOWED,
    CODE_MISSING_FILE,
    CODE_NOT_FOUND,
    ERROR_STATUS,
    MESSAGE_INTERNAL_ERROR,
    MESSAGE_INVALID_REQUEST,
    MESSAGE_METHOD_NOT_ALLOWED,
    MESSAGE_MISSING_FILE,
    MESSAGE_NOT_FOUND,
    MESSAGE_ROUTE_NOT_FOUND,
    error_body,
)
from src.service import UploadError

Response = Tuple[int, Dict[str, Any]]  # (HTTP status, JSON body)


def upload_error_response(error: UploadError) -> Response:
    """Response for a rejected upload (empty, too large, not text)."""
    status = ERROR_STATUS.get(error.code, 400)
    return status, error_body(error.code, error.message, error.details)


def http_status_response(status: int) -> Response:
    """Response for an HTTP error raised by the framework (404, 405, 400, ...)."""
    if status == 404:
        code, message = CODE_NOT_FOUND, MESSAGE_ROUTE_NOT_FOUND
    elif status == 405:
        code, message = CODE_METHOD_NOT_ALLOWED, MESSAGE_METHOD_NOT_ALLOWED
    elif status >= 500:
        code, message = CODE_INTERNAL_ERROR, MESSAGE_INTERNAL_ERROR
    else:
        code, message = CODE_INVALID_REQUEST, MESSAGE_INVALID_REQUEST
    return ERROR_STATUS[code], error_body(code, message)


def validation_response(errors: Iterable[Dict[str, Any]]) -> Response:
    """Response for request-validation failures.

    A missing or non-file ``file`` field is reported as ``missing_file``;
    anything else as ``invalid_request``.
    """
    for error in errors:
        location = error.get("loc", ())
        if "file" in location:
            return ERROR_STATUS[CODE_MISSING_FILE], error_body(
                CODE_MISSING_FILE, MESSAGE_MISSING_FILE
            )
    return ERROR_STATUS[CODE_INVALID_REQUEST], error_body(
        CODE_INVALID_REQUEST, MESSAGE_INVALID_REQUEST
    )


def not_found_response() -> Response:
    """Response for an unknown, malformed or expired analysis ID."""
    return ERROR_STATUS[CODE_NOT_FOUND], error_body(CODE_NOT_FOUND, MESSAGE_NOT_FOUND)


def internal_error_response() -> Response:
    """Response for an unexpected failure. Never includes exception details."""
    return ERROR_STATUS[CODE_INTERNAL_ERROR], error_body(
        CODE_INTERNAL_ERROR, MESSAGE_INTERNAL_ERROR
    )
