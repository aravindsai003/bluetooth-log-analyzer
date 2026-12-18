"""Pure-ASGI gate: when accounts are required, no API request gets past without a valid session.

It sits *outside* the upload admission and size-limit middleware and *inside* CORS, so:

* an unauthenticated request is refused (401) before any of its body is read, parsed or buffered
  (FastAPI would otherwise parse a multipart upload before it ever looks at a dependency), and
  takes no upload slot;
* the 401 still carries CORS headers, so a page on an allowed origin can read it.

The gate checks the ``Authorization: Bearer <token>`` header against the sessions in the database
(a blocking call, so it runs in a worker thread, never on the event loop), and hands the caller's
identity to the application through ``scope["state"]``. A role change or a disabled account takes
effect on the very next request because nothing about the user is cached.
"""

import asyncio
import json
import logging
from typing import Any, Callable, Dict, Iterable, Optional

from src.auth.models import Principal
from src.contract import (
    CODE_FORBIDDEN,
    CODE_INTERNAL_ERROR,
    CODE_UNAUTHORIZED,
    ERROR_STATUS,
    MESSAGE_FORBIDDEN_ADMIN,
    MESSAGE_INTERNAL_ERROR,
    MESSAGE_UNAUTHORIZED,
    error_body,
)

logger = logging.getLogger("btla.web")

Scope = Dict[str, Any]


def bearer_token(scope: Scope) -> Optional[str]:
    """The token from an ``Authorization: Bearer ...`` header, or None."""
    for name, value in scope.get("headers", []):
        if name == b"authorization":
            try:
                text = value.decode("latin-1")
            except UnicodeDecodeError:
                return None
            scheme, _, token = text.partition(" ")
            if scheme.lower() == "bearer" and token.strip():
                return token.strip()
            return None
    return None


class AuthGateMiddleware:
    def __init__(
        self,
        app: Callable,
        authenticate: Callable[[str], Optional[Principal]],
        public_paths: Iterable[str],
        prefix: str = "/api/",
        admin_prefix: Optional[str] = None,
    ) -> None:
        self.app = app
        self._authenticate = authenticate
        self._public = frozenset(public_paths)
        self._prefix = prefix
        self._admin_prefix = admin_prefix

    async def __call__(self, scope: Scope, receive: Callable, send: Callable) -> None:
        path = scope.get("path", "")
        if (scope["type"] != "http" or not path.startswith(self._prefix)
                or path in self._public or scope.get("method") == "OPTIONS"):
            await self.app(scope, receive, send)
            return
        token = bearer_token(scope)
        principal = None
        if token is not None:
            loop = asyncio.get_running_loop()
            try:
                principal = await loop.run_in_executor(None, self._authenticate, token)
            except Exception as exc:  # noqa: BLE001 - fail closed, but say it is a server problem
                logger.error("Could not check a session: %s", type(exc).__name__)
                await self._respond(send, ERROR_STATUS[CODE_INTERNAL_ERROR],
                                    error_body(CODE_INTERNAL_ERROR, MESSAGE_INTERNAL_ERROR))
                return
        if principal is None:
            await self._refuse(send)
            return
        if (self._admin_prefix and path.startswith(self._admin_prefix) and not principal.is_admin):
            # Before the body is read, so a non-admin always gets the same 403, however malformed
            # the request.
            await self._respond(send, ERROR_STATUS[CODE_FORBIDDEN], error_body(
                CODE_FORBIDDEN, MESSAGE_FORBIDDEN_ADMIN, {"reason": "admin_required"}))
            return
        state = scope.setdefault("state", {})
        state["principal"] = principal
        state["token"] = token
        await self.app(scope, receive, send)

    @classmethod
    async def _refuse(cls, send: Callable) -> None:
        await cls._respond(send, ERROR_STATUS[CODE_UNAUTHORIZED],
                           error_body(CODE_UNAUTHORIZED, MESSAGE_UNAUTHORIZED),
                           [(b"www-authenticate", b'Bearer realm="btla"')])

    @staticmethod
    async def _respond(send: Callable, status: int, content: dict,
                       extra: Optional[list] = None) -> None:
        body = json.dumps(content).encode("utf-8")
        await send({
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"cache-control", b"no-store"),
                (b"x-content-type-options", b"nosniff"),
            ] + (extra or []),
        })
        await send({"type": "http.response.body", "body": body})
