"""Reject oversized request bodies while they are still being received.

A framework normally reads (and stores) a whole multipart upload before the
application code can look at its size. This middleware sits in front of the
framework and stops the request as soon as it exceeds the limit:

* if the client declares a ``Content-Length`` over the limit, the request is
  rejected immediately without reading the body;
* otherwise (chunked uploads, or a false ``Content-Length``) the bytes are
  counted as they stream in, and reading is cut off at the limit.

It is plain ASGI, with no dependency on FastAPI or Starlette. Whatever the
inner application answers once the limit is hit is discarded and replaced by
the contract's ``413 file_too_large`` response.
"""

import json
from typing import Any, Awaitable, Callable, Dict, Optional

from src.contract import CODE_FILE_TOO_LARGE, ERROR_STATUS, error_body

Scope = Dict[str, Any]
Message = Dict[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]


class BodySizeLimitMiddleware:
    """ASGI middleware enforcing a maximum request body size.

    Args:
        app: The ASGI application to protect.
        max_body_bytes: Largest allowed request body (file plus multipart framing).
        file_limit_bytes: The file size limit quoted in the error message and
            details (what the API documents to clients).
    """

    def __init__(self, app: ASGIApp, max_body_bytes: int, file_limit_bytes: int) -> None:
        self.app = app
        self.max_body_bytes = max_body_bytes
        self.file_limit_bytes = file_limit_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        declared = _declared_length(scope)
        if declared is not None and declared > self.max_body_bytes:
            await self._send_rejection(send)
            return

        state = {"received": 0, "exceeded": False, "responded": False}

        async def limited_receive() -> Message:
            if state["exceeded"]:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                state["received"] += len(message.get("body", b""))
                if state["received"] > self.max_body_bytes:
                    state["exceeded"] = True
                    # To the application this looks like the client hung up.
                    return {"type": "http.disconnect"}
            return message

        async def guarded_send(message: Message) -> None:
            if state["exceeded"]:
                # Discard whatever the application answers (usually a 400 caused
                # by the cut-off body) and send the real reason instead, once.
                if not state["responded"]:
                    state["responded"] = True
                    await self._send_rejection(send)
                return
            await send(message)

        try:
            await self.app(scope, limited_receive, guarded_send)
        except Exception:
            if not state["exceeded"]:
                raise
        if state["exceeded"] and not state["responded"]:
            state["responded"] = True
            await self._send_rejection(send)

    async def _send_rejection(self, send: Send) -> None:
        """Send the ``413 file_too_large`` response."""
        body = json.dumps(
            error_body(
                CODE_FILE_TOO_LARGE,
                f"The file is larger than the {self.file_limit_bytes} byte limit.",
                {"max_bytes": self.file_limit_bytes, "received_bytes": None},
            ),
            ensure_ascii=False,
        ).encode("utf-8")
        await send({
            "type": "http.response.start",
            "status": ERROR_STATUS[CODE_FILE_TOO_LARGE],
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"connection", b"close"),
                (b"cache-control", b"no-store"),
            ],
        })
        await send({"type": "http.response.body", "body": body})


def _declared_length(scope: Scope) -> Optional[int]:
    """The request's declared Content-Length, or None if absent or invalid."""
    for name, value in scope.get("headers", []):
        if name.lower() == b"content-length":
            try:
                length = int(value)
            except ValueError:
                return None
            return length if length >= 0 else None
    return None
