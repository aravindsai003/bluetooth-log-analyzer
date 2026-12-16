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

The same middleware also stops an admitted upload from holding its permit forever.
A client that connects and then goes quiet, or sends a byte every few seconds, would
otherwise occupy one of the few slots indefinitely and lock everyone else out. Two
limits apply to *receiving the request body* of an upload (not to the analysis
afterwards):

* **idle timeout**: no data for this long (the wait for the first byte counts);
* **total timeout**: the body took this long to arrive, however steadily.

When either fires, the application is told the client hung up (its read fails and
it stops), whatever it answers is discarded, and the client gets ``408
request_timeout`` instead. The permit is returned when the application is done.

Plain ASGI with no framework dependency, like :mod:`src.web.limits`.
"""

import asyncio
import json
import threading
from typing import Any, Awaitable, Callable, Dict, Optional

from src.contract import (
    ANALYZE_PATH,
    CODE_BUSY,
    CODE_REQUEST_TIMEOUT,
    ERROR_STATUS,
    MESSAGE_BUSY,
    MESSAGE_TIMEOUT_IDLE,
    MESSAGE_TIMEOUT_TOTAL,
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
        idle_timeout: Seconds without incoming data after which an upload is cancelled
            (``None`` for no limit).
        total_timeout: Seconds after which an upload still receiving its body is
            cancelled (``None`` for no limit).
    """

    def __init__(
        self,
        app: ASGIApp,
        max_concurrent: int,
        path: str = ANALYZE_PATH,
        idle_timeout: Optional[float] = None,
        total_timeout: Optional[float] = None,
    ) -> None:
        if max_concurrent < 1:
            raise ValueError("max_concurrent must be at least 1")
        for name, value in (("idle_timeout", idle_timeout), ("total_timeout", total_timeout)):
            if value is not None and value <= 0:
                raise ValueError(f"{name} must be positive")
        self.app = app
        self.max_concurrent = max_concurrent
        self.path = path
        self.idle_timeout = idle_timeout
        self.total_timeout = total_timeout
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
            await self._run_with_timeouts(scope, receive, send)
        finally:
            self._release()

    async def _run_with_timeouts(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Run the application, cancelling the upload if its body is too slow."""
        if self.idle_timeout is None and self.total_timeout is None:
            await self.app(scope, receive, send)
            return

        loop = asyncio.get_running_loop()
        deadline = None if self.total_timeout is None else loop.time() + self.total_timeout
        state: Dict[str, Any] = {"timed_out": None, "body_done": False, "responded": False}

        async def timed_receive() -> Message:
            if state["timed_out"] is not None:
                return {"type": "http.disconnect"}  # to the application: the client hung up
            if state["body_done"]:
                return await receive()  # waiting for a disconnect is not a slow upload
            wait = self.idle_timeout
            reason = "idle"
            if deadline is not None:
                remaining = deadline - loop.time()
                if wait is None or remaining <= wait:
                    wait, reason = max(remaining, 0.0), "total"
            try:
                message = await asyncio.wait_for(receive(), timeout=wait)
            except asyncio.TimeoutError:
                state["timed_out"] = reason
                return {"type": "http.disconnect"}
            if message["type"] == "http.request" and not message.get("more_body", False):
                state["body_done"] = True
            return message

        async def guarded_send(message: Message) -> None:
            if state["timed_out"] is not None:
                # Whatever the application answers (usually a 400 caused by the cut-off
                # body) is replaced by the real reason, once.
                if not state["responded"]:
                    state["responded"] = True
                    await self._send_timeout(send, state["timed_out"])
                return
            await send(message)

        try:
            await self.app(scope, timed_receive, guarded_send)
        except Exception:
            if state["timed_out"] is None:
                raise
        if state["timed_out"] is not None and not state["responded"]:
            state["responded"] = True
            await self._send_timeout(send, state["timed_out"])

    async def _send_timeout(self, send: Send, reason: str) -> None:
        """Send the ``408 request_timeout`` response."""
        seconds = self.idle_timeout if reason == "idle" else self.total_timeout
        template = MESSAGE_TIMEOUT_IDLE if reason == "idle" else MESSAGE_TIMEOUT_TOTAL
        shown = int(seconds) if float(seconds).is_integer() else seconds
        body = json.dumps(
            error_body(
                CODE_REQUEST_TIMEOUT,
                template.format(seconds=shown),
                {"reason": reason, "timeout_seconds": shown},
            ),
            ensure_ascii=False,
        ).encode("utf-8")
        await send({
            "type": "http.response.start",
            "status": ERROR_STATUS[CODE_REQUEST_TIMEOUT],
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"connection", b"close"),
                (b"cache-control", b"no-store"),
                (b"x-content-type-options", b"nosniff"),
            ],
        })
        await send({"type": "http.response.body", "body": body})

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
