"""Tiny helpers to call an ASGI application directly, without a server or a
test client, so the web helpers can be tested without FastAPI or httpx."""

import asyncio
import json
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple


class Response:
    """What an ASGI application answered."""

    def __init__(self, messages: List[Dict[str, Any]]):
        self.messages = messages
        starts = [m for m in messages if m["type"] == "http.response.start"]
        self.start_count = len(starts)
        self.status: Optional[int] = starts[0]["status"] if starts else None
        self.headers: Dict[str, str] = {
            name.decode().lower(): value.decode()
            for name, value in (starts[0]["headers"] if starts else [])
        }
        self.body = b"".join(m.get("body", b"") for m in messages
                             if m["type"] == "http.response.body")

    def json(self) -> Any:
        return json.loads(self.body)


def call_asgi(
    app: Any,
    method: str = "POST",
    path: str = "/",
    headers: Optional[Sequence[Tuple[str, str]]] = None,
    body_chunks: Iterable[bytes] = (b"",),
    content_length: Optional[int] = None,
) -> Response:
    """Send one HTTP request to ``app`` and collect everything it sends back.

    ``body_chunks`` are delivered one by one, like a streaming upload.
    ``content_length`` adds a Content-Length header (it may deliberately lie).
    """
    chunks = list(body_chunks)
    header_list = [(k.lower().encode(), v.encode()) for k, v in (headers or [])]
    if content_length is not None:
        header_list.append((b"content-length", str(content_length).encode()))
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": header_list,
        "server": ("testserver", 80),
        "client": ("127.0.0.1", 12345),
        "scheme": "http",
        "root_path": "",
    }

    async def run() -> Response:
        pending = list(chunks)
        sent: List[Dict[str, Any]] = []
        disconnected = asyncio.Event()

        async def receive() -> Dict[str, Any]:
            if pending:
                body = pending.pop(0)
                return {"type": "http.request", "body": body, "more_body": bool(pending)}
            await disconnected.wait()  # nothing more to say; wait to be told to stop
            return {"type": "http.disconnect"}

        async def send(message: Dict[str, Any]) -> None:
            sent.append(message)
            if message["type"] == "http.response.body" and not message.get("more_body"):
                disconnected.set()

        await asyncio.wait_for(app(scope, receive, send), timeout=10)
        return Response(sent)

    return asyncio.run(run())


def multipart_body(field: str, filename: str, content: bytes, boundary: str = "BOUNDARY") -> Tuple[bytes, str]:
    """Build a multipart/form-data body with one file; returns (body, content-type)."""
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'
        "Content-Type: text/plain\r\n\r\n"
    ).encode() + content + f"\r\n--{boundary}--\r\n".encode()
    return body, f"multipart/form-data; boundary={boundary}"


def split(data: bytes, size: int) -> List[bytes]:
    """Cut bytes into chunks of at most ``size`` bytes."""
    return [data[i:i + size] for i in range(0, len(data), size)] or [b""]
