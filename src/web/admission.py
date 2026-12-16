"""Admission control for uploads: refuse the surplus before its body is read.

Every upload is buffered in memory (up to the size limit) while the multipart
body is parsed, and then analysed, which can take tens of megabytes more. A
limit on *analyses* alone does not help: by the time an analysis waits for a
turn, its whole upload is already held in memory. So the limit has to sit in
front of body parsing.

:class:`UploadAdmissionMiddleware` lets at most ``max_concurrent`` uploads be
inside the application at once, from the moment the request arrives until its
response has been produced. The next one is answered at once with
``503 busy`` and ``Retry-After``; its body is never read, buffered or parsed. There is
deliberately no queue: a queue of waiting uploads would be the unbounded memory
this prevents, and a clear refusal lets the client decide when to retry.

Plain ASGI with no framework dependency, like :mod:`src.web.limits`.
"""

import json
import threading
from typing import Any, Awaitable, Callable, Dict

from src.contract import (
    ANALYZE_PATH,
    CODE_BUSY,
    ERROR_STATUS,
    MESSAGE_BUSY,
    error_body,
)

Scope = Dict[str, Any]
Message = Dict[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

# Seconds a refused client is told to wait. Analyses normally take well under a second.
RETRY_AFTER_SECONDS = 2


class UploadAdmissionMiddleware:
    """ASGI middleware: at most ``max_concurrent`` uploads are in flight at once.

    Only ``POST`` to the analyze endpoint is counted; every other request passes
    straight through.

    The count is a plain integer guarded by a lock that is held for a few
    instructions and never across an ``await``, so it cannot stall the event
    loop. The permit is returned in a ``finally`` block, which runs when the
    application finishes, raises, or is cancelled because the client went away.

    Args:
        app: The ASGI application to protect.
        max_concurrent: How many uploads may be inside the application at once.
        path: The upload endpoint's path.
    """

    def __init__(self, app: ASGIApp, max_concurrent: int, path: str = ANALYZE_PATH) -> None:
        if max_concurrent < 1:
            raise ValueError("max_concurrent must be at least 1")
        self.app = app
        self.max_concurrent = max_concurrent
        self.path = path
        self._lock = threading.Lock()
        self._in_flight = 0

    @property
    def in_flight(self) -> int:
        """How many uploads are inside the application right now."""
        return self._in_flight

    def _admit(self) -> bool:
        with self._lock:
            if self._in_flight >= self.max_concurrent:
                return False
            self._in_flight += 1
            return True

    def _release(self) -> None:
        with self._lock:
            self._in_flight -= 1

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope.get("method", "").upper() != "POST"
            or scope.get("path") != self.path
        ):
            await self.app(scope, receive, send)
            return

        if not self._admit():
            await self._refuse(send)  # note: ``receive`` is never called, the body is not read
            return
        try:
            await self.app(scope, receive, send)
        finally:
            self._release()

    async def _refuse(self, send: Send) -> None:
        body = json.dumps(
            error_body(CODE_BUSY, MESSAGE_BUSY, {"max_concurrent_uploads": self.max_concurrent}),
            ensure_ascii=False,
        ).encode("utf-8")
        await send({
            "type": "http.response.start",
            "status": ERROR_STATUS[CODE_BUSY],
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"cache-control", b"no-store"),
                (b"retry-after", str(RETRY_AFTER_SECONDS).encode("ascii")),
                (b"x-content-type-options", b"nosniff"),
            ],
        })
        await send({"type": "http.response.body", "body": body})
