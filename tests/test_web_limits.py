"""Tests for src/web/limits.py (the upload size limiter) and src/web/errors.py.

The limiter is plain ASGI, so most tests use a hand-written application. One
group uses a real Starlette application (the toolkit FastAPI is built on) to
prove the cut-off works with real multipart parsing.
"""

import json

import pytest

from src.contract import ERROR_STATUS
from src.service import CODE_EMPTY_FILE, CODE_FILE_TOO_LARGE, UploadError
from src.web import errors
from src.web.limits import BodySizeLimitMiddleware
from tests.asgi_utils import call_asgi, multipart_body, split

LIMIT = 1000  # request body limit used by these tests
FILE_LIMIT = 900


# --- a hand-written application --------------------------------------------

async def reading_app(scope, receive, send):
    """Reads the whole body and answers 200 with its size."""
    total = 0
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            break
        total += len(message.get("body", b""))
        if not message.get("more_body"):
            break
    body = json.dumps({"size": total}).encode()
    await send({"type": "http.response.start", "status": 200,
                "headers": [(b"content-type", b"application/json")]})
    await send({"type": "http.response.body", "body": body})


def _wrapped(app=reading_app):
    return BodySizeLimitMiddleware(app, max_body_bytes=LIMIT, file_limit_bytes=FILE_LIMIT)


def test_small_body_passes_through_untouched():
    response = call_asgi(_wrapped(), body_chunks=[b"x" * 500], content_length=500)

    assert response.status == 200
    assert response.json() == {"size": 500}


def test_body_exactly_at_the_limit_is_allowed():
    response = call_asgi(_wrapped(), body_chunks=[b"x" * LIMIT], content_length=LIMIT)

    assert response.status == 200
    assert response.json() == {"size": LIMIT}


def test_declared_length_over_the_limit_is_rejected_without_reading():
    calls = []

    async def spy_app(scope, receive, send):
        calls.append("called")

    response = call_asgi(_wrapped(spy_app), body_chunks=[b"x" * 10], content_length=LIMIT + 1)

    assert calls == []  # the application never even started
    assert response.status == 413
    assert response.headers["content-type"] == "application/json"
    assert response.headers["connection"] == "close"
    assert response.json() == {"error": {
        "code": CODE_FILE_TOO_LARGE,
        "message": f"The file is larger than the {FILE_LIMIT} byte limit.",
        "details": {"max_bytes": FILE_LIMIT, "received_bytes": None},
    }}


def test_streaming_body_over_the_limit_is_cut_off():
    # No Content-Length at all (chunked upload).
    response = call_asgi(_wrapped(), body_chunks=split(b"x" * 5000, 300))

    assert response.status == 413
    assert response.start_count == 1
    assert response.json()["error"]["code"] == CODE_FILE_TOO_LARGE


def test_lying_content_length_is_still_caught_while_streaming():
    response = call_asgi(_wrapped(), body_chunks=split(b"x" * 5000, 300), content_length=10)

    assert response.status == 413
    assert response.start_count == 1


def test_reading_stops_at_the_limit():
    seen = []

    async def counting_app(scope, receive, send):
        total = 0
        while True:
            message = await receive()
            if message["type"] != "http.request":
                break
            total += len(message["body"])
            seen.append(total)
            if not message.get("more_body"):
                break
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    call_asgi(_wrapped(counting_app), body_chunks=split(b"x" * 100000, 400))

    assert max(seen) <= LIMIT + 400  # at most one chunk past the limit was read


def test_the_applications_own_response_is_replaced():
    async def answers_400(scope, receive, send):
        while (await receive())["type"] == "http.request":
            pass
        await send({"type": "http.response.start", "status": 400,
                    "headers": [(b"x-from-app", b"yes")]})
        await send({"type": "http.response.body", "body": b"bad"})

    response = call_asgi(_wrapped(answers_400), body_chunks=split(b"x" * 5000, 300))

    assert response.status == 413
    assert "x-from-app" not in response.headers
    assert b"bad" not in response.body
    assert response.start_count == 1


def test_an_exception_caused_by_the_cut_off_becomes_413():
    async def crashes(scope, receive, send):
        while (await receive())["type"] == "http.request":
            pass
        raise RuntimeError("client went away")

    response = call_asgi(_wrapped(crashes), body_chunks=split(b"x" * 5000, 300))

    assert response.status == 413


def test_exceptions_unrelated_to_the_limit_still_propagate():
    async def crashes(scope, receive, send):
        raise RuntimeError("real bug")

    with pytest.raises(RuntimeError, match="real bug"):
        call_asgi(_wrapped(crashes), body_chunks=[b"small"], content_length=5)


def test_application_that_never_responds_to_an_oversized_body_still_gets_413():
    async def silent(scope, receive, send):
        while (await receive())["type"] == "http.request":
            pass

    response = call_asgi(_wrapped(silent), body_chunks=split(b"x" * 5000, 300))

    assert response.status == 413


@pytest.mark.parametrize("value", ["abc", "-5", "", "1e3"])
def test_invalid_content_length_is_ignored_not_trusted(value):
    response = call_asgi(
        _wrapped(), headers=[("content-length", value)], body_chunks=[b"x" * 100]
    )

    assert response.status == 200


def test_non_http_scopes_pass_through():
    seen = []

    async def lifespan_app(scope, receive, send):
        seen.append(scope["type"])

    import asyncio

    asyncio.run(_wrapped(lifespan_app)({"type": "lifespan"}, None, None))

    assert seen == ["lifespan"]


# --- with a real Starlette application ---------------------------------------

starlette = pytest.importorskip("starlette")


def _starlette_app(convert_errors_to_400=False):
    from starlette.applications import Starlette
    from starlette.exceptions import HTTPException
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    async def upload(request):
        try:
            form = await request.form()
            data = await form["file"].read()
        except Exception as exc:
            if convert_errors_to_400:
                # FastAPI does exactly this when reading the body fails.
                raise HTTPException(status_code=400, detail="error parsing the body") from exc
            raise
        return JSONResponse({"size": len(data)})

    return Starlette(routes=[Route("/upload", upload, methods=["POST"])])


def _upload(app, size, content_length=True, chunk=700):
    body, content_type = multipart_body("file", "bt.log", b"y" * size)
    return call_asgi(
        app, path="/upload", headers=[("content-type", content_type)],
        body_chunks=split(body, chunk),
        content_length=len(body) if content_length else None,
    )


def test_real_multipart_upload_under_the_limit_works():
    app = BodySizeLimitMiddleware(_starlette_app(), 5000, 4000)

    response = _upload(app, size=3000)

    assert response.status == 200
    assert response.json() == {"size": 3000}


@pytest.mark.parametrize("convert", [False, True])
@pytest.mark.parametrize("with_length", [True, False])
def test_real_multipart_upload_over_the_limit_gets_413(convert, with_length):
    app = BodySizeLimitMiddleware(_starlette_app(convert), 5000, 4000)

    response = _upload(app, size=20000, content_length=with_length)

    assert response.status == 413
    assert response.start_count == 1
    assert response.json()["error"]["details"]["max_bytes"] == 4000


# --- error mapping -----------------------------------------------------------

def test_upload_errors_map_to_their_status_and_envelope():
    error = UploadError(CODE_FILE_TOO_LARGE, "too big", {"max_bytes": 1, "received_bytes": 2})

    status, body = errors.upload_error_response(error)

    assert status == 413
    assert body == {"error": {"code": CODE_FILE_TOO_LARGE, "message": "too big",
                              "details": {"max_bytes": 1, "received_bytes": 2}}}


def test_unknown_upload_error_codes_default_to_400():
    status, body = errors.upload_error_response(UploadError("something_new", "x"))

    assert status == 400
    assert body["error"]["code"] == "something_new"


@pytest.mark.parametrize(
    "status, expected_status, code",
    [
        (404, 404, "not_found"),
        (405, 405, "method_not_allowed"),
        (400, 400, "invalid_request"),
        (401, 400, "invalid_request"),
        (422, 400, "invalid_request"),
        (500, 500, "internal_error"),
        (503, 500, "internal_error"),
    ],
)
def test_framework_http_errors_use_the_contract_envelope(status, expected_status, code):
    got_status, body = errors.http_status_response(status)

    assert got_status == expected_status == ERROR_STATUS[code]
    assert body["error"]["code"] == code
    assert body["error"]["details"] == {}


def test_missing_file_validation_error():
    status, body = errors.validation_response(
        [{"loc": ("body", "file"), "msg": "Field required", "type": "missing"}]
    )

    assert (status, body["error"]["code"]) == (400, "missing_file")


def test_other_validation_errors_are_invalid_requests():
    status, body = errors.validation_response([{"loc": ("query", "x"), "msg": "bad"}])

    assert (status, body["error"]["code"]) == (400, "invalid_request")


def test_validation_with_no_error_details_is_an_invalid_request():
    assert errors.validation_response([])[1]["error"]["code"] == "invalid_request"


def test_not_found_and_internal_error_do_not_leak_details():
    assert errors.not_found_response()[0] == 404
    status, body = errors.internal_error_response()

    assert status == 500
    assert "Traceback" not in json.dumps(body)


def test_empty_file_code_maps_to_400():
    assert errors.upload_error_response(UploadError(CODE_EMPTY_FILE, "e"))[0] == 400
