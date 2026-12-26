"""Map failures to the API's error envelope (pure functions, no framework)."""

import os
from typing import Any, Dict, Iterable, Tuple

from src.contract import (
    CODE_INTERNAL_ERROR,
    CODE_INVALID_REQUEST,
    CODE_METHOD_NOT_ALLOWED,
    CODE_MISSING_FILE,
    CODE_NOT_FOUND,
    CODE_STORAGE_FULL,
    ERROR_STATUS,
    MESSAGE_INTERNAL_ERROR,
    MESSAGE_INVALID_REQUEST,
    MESSAGE_METHOD_NOT_ALLOWED,
    MESSAGE_MISSING_FILE,
    MESSAGE_NOT_FOUND,
    MESSAGE_ROUTE_NOT_FOUND,
    MESSAGE_STORAGE_FULL,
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


def storage_full_response(scope: str) -> Response:
    """Response (507) for an analysis that was not saved because a storage limit was reached.

    ``details.scope`` says which one (``user``, ``server`` or ``disk``). No sizes are given: they
    would reveal how much other people have stored.
    """
    scope = scope if scope in MESSAGE_STORAGE_FULL else "server"
    return ERROR_STATUS[CODE_STORAGE_FULL], error_body(
        CODE_STORAGE_FULL, MESSAGE_STORAGE_FULL[scope], {"scope": scope}
    )


def internal_error_response() -> Response:
    """Response for an unexpected failure. Never includes exception details."""
    return ERROR_STATUS[CODE_INTERNAL_ERROR], error_body(
        CODE_INTERNAL_ERROR, MESSAGE_INTERNAL_ERROR
    )


def describe_failure(exc: BaseException) -> str:
    """A one-line description of an unexpected failure that is safe to log.

    It names the exception type (and the types it was raised from) and the
    place in the code where it happened, but **never the exception's message or
    arguments**: those can quote part of the uploaded log (Bluetooth addresses,
    device names), a file name or a database path.
    """
    kinds = []
    current: Any = exc
    while current is not None and len(kinds) < 4:
        kinds.append(type(current).__name__)
        current = current.__cause__ or current.__context__
    last = exc.__traceback__
    while last is not None and last.tb_next is not None:
        last = last.tb_next
    where = ""
    if last is not None:
        code = last.tb_frame.f_code
        where = f" at {os.path.basename(code.co_filename)}:{last.tb_lineno} in {code.co_name}"
    return " <- ".join(kinds) + where
