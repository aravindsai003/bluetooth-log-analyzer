"""Refuse requests that a web page on another site could be making.

The API has no login: it is meant to be reached from this computer only. Two
attacks work against such a server even when it listens on ``127.0.0.1``, because
they are carried out by the *user's own browser*:

* **DNS rebinding.** A hostile page's own domain is switched to point at
  ``127.0.0.1``. The browser then treats the API as that page's own origin, so
  CORS does not apply and the page can read every saved analysis. The request
  still carries the attacker's name in its ``Host`` header, so refusing unknown
  ``Host`` values stops it.
* **Cross-site writes.** A page can submit a form (``POST``) to ``localhost``
  without CORS permission; it cannot read the answer, but it could fill the
  history with junk and push real analyses out. Browsers always send an
  ``Origin`` header on such requests, so a write whose ``Origin`` is neither
  allowed nor the server's own is refused.

The middleware also adds headers that stop other sites from framing the app
(clickjacking). It is plain ASGI with no framework dependency, like
:mod:`src.web.limits`.
"""

import json
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import urlsplit

from src.contract import (
    CODE_FORBIDDEN,
    ERROR_STATUS,
    MESSAGE_FORBIDDEN_HOST,
    MESSAGE_FORBIDDEN_ORIGIN,
    error_body,
)

Scope = Dict[str, Any]
Message = Dict[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

# Methods that do not change anything; a cross-site page cannot read their answers
# (CORS), and the Host check already covers DNS rebinding.
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

# Response headers a browser page on an allowed origin may read. One list, used by the CORS
# middleware for normal responses and by this guard for its own refusals.
CORS_EXPOSE_HEADERS: Tuple[str, ...] = ("Location", "Content-Disposition", "Retry-After")

SECURITY_HEADERS: Tuple[Tuple[bytes, bytes], ...] = (
    (b"x-frame-options", b"DENY"),
    (b"content-security-policy", b"frame-ancestors 'none'"),
    (b"referrer-policy", b"no-referrer"),
)


def host_name(host_header: str) -> str:
    """The host name in a ``Host`` header: lower-case, without port or IPv6 brackets."""
    value = host_header.strip().lower()
    if value.startswith("["):  # [::1]:8000
        end = value.find("]")
        return value[1:end] if end != -1 else value
    if value.count(":") == 1:  # name:port or 1.2.3.4:port
        return value.split(":", 1)[0]
    return value  # bare name, or an unbracketed IPv6 address


def host_allowed(host_header: Optional[str], allowed_hosts: Iterable[str]) -> bool:
    """True if the ``Host`` header names a host the server answers to."""
    allowed = set(allowed_hosts)
    if "*" in allowed:
        return True
    if not host_header:
        return False
    return host_name(host_header) in allowed


def origin_allowed(
    origin: str, host_header: Optional[str], allowed_origins: Iterable[str]
) -> bool:
    """True if a write from ``origin`` should be accepted.

    That is the case when the origin is listed (``BTLA_CORS_ORIGINS``) or is the
    server's own address (the app served by ``python -m src.web``).
    """
    listed = {o.rstrip("/").lower() for o in allowed_origins}
    if "*" in listed or origin.rstrip("/").lower() in listed:
        return True
    if not host_header:
        return False
    try:
        netloc = urlsplit(origin).netloc.lower()
    except ValueError:
        return False
    return bool(netloc) and netloc == host_header.strip().lower()


def cors_headers_for_refusal(
    origin: Optional[str], allowed_origins: Iterable[str]
) -> List[Tuple[bytes, bytes]]:
    """CORS headers for a refusal, only if ``origin`` is one the operator listed.

    The guard sits outside the CORS middleware (so that a wrong ``Host`` is refused before
    anything else, preflights included), which means its 403 would carry no CORS headers and a
    page on a *listed* origin could not read why its request failed. This gives the refusal the
    same headers a normal answer would have, to listed origins only: an unlisted origin (the
    DNS-rebinding page, any other site) still gets none, so the refusal stays unreadable to it.
    """
    if not origin:
        return []
    listed = {o.rstrip("/").lower() for o in allowed_origins}
    if "*" in listed:
        allow = b"*"
    elif origin.rstrip("/").lower() in listed:
        allow = origin.encode("latin-1", errors="ignore")
    else:
        return []
    return [
        (b"access-control-allow-origin", allow),
        (b"access-control-expose-headers", ", ".join(CORS_EXPOSE_HEADERS).encode("ascii")),
        (b"vary", b"Origin"),
    ]


class RequestGuardMiddleware:
    """ASGI middleware: check ``Host`` and ``Origin``, add anti-framing headers.

    Args:
        app: The ASGI application to protect.
        allowed_hosts: Host names that may be used (``*`` allows any).
        allowed_origins: Origins allowed to make writes from a browser page.
    """

    def __init__(
        self, app: ASGIApp, allowed_hosts: Sequence[str], allowed_origins: Sequence[str]
    ) -> None:
        self.app = app
        self.allowed_hosts = tuple(allowed_hosts)
        self.allowed_origins = tuple(allowed_origins)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = _headers(scope)
        host = headers.get("host")
        if not host_allowed(host, self.allowed_hosts):
            await self._refuse(send, MESSAGE_FORBIDDEN_HOST, "host", headers.get("origin"))
            return
        origin = headers.get("origin")
        if (
            origin is not None
            and scope.get("method", "GET").upper() not in _SAFE_METHODS
            and not origin_allowed(origin, host, self.allowed_origins)
        ):
            await self._refuse(send, MESSAGE_FORBIDDEN_ORIGIN, "origin", origin)
            return

        async def guarded_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                message = dict(message, headers=_with_security_headers(message.get("headers", [])))
            await send(message)

        await self.app(scope, receive, guarded_send)

    async def _refuse(
        self, send: Send, message: str, reason: str, origin: Optional[str] = None
    ) -> None:
        """Send the ``403 forbidden`` response (the body never echoes the request).

        A listed ``origin`` also gets the CORS headers, so its page can read the reason.
        """
        body = json.dumps(
            error_body(CODE_FORBIDDEN, message, {"reason": reason}), ensure_ascii=False
        ).encode("utf-8")
        await send({
            "type": "http.response.start",
            "status": ERROR_STATUS[CODE_FORBIDDEN],
            "headers": _with_security_headers([
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"cache-control", b"no-store"),
                (b"x-content-type-options", b"nosniff"),
            ] + cors_headers_for_refusal(origin, self.allowed_origins)),
        })
        await send({"type": "http.response.body", "body": body})


def _headers(scope: Scope) -> Dict[str, str]:
    """Request headers as a lower-case dict (first value wins)."""
    result: Dict[str, str] = {}
    for name, value in scope.get("headers", []):
        key = name.decode("latin-1").lower()
        result.setdefault(key, value.decode("latin-1"))
    return result


def _with_security_headers(headers: Iterable[Tuple[bytes, bytes]]) -> List[Tuple[bytes, bytes]]:
    """``headers`` plus the security headers the response does not already set."""
    present = {name.lower() for name, _ in headers}
    extra = [(n, v) for n, v in SECURITY_HEADERS if n not in present]
    return list(headers) + extra
