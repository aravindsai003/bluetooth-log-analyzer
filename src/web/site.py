"""Serve the web app's static files next to the API, from the same server.

Why a wrapper and not ``app.mount("/", StaticFiles(...))``: a mount at ``/``
matches every path, including ``/api/...`` requests that FastAPI would answer
with ``405 method_not_allowed`` (a ``GET`` on the POST-only ``/api/analyze``).
A mount would turn those into ``404``. This wrapper sends every ``/api`` path
straight to the API, untouched, and only other paths to the files, so the API's
documented behaviour is identical with or without the site.
"""

from pathlib import Path
from typing import Union

from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import JSONResponse
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Receive, Scope, Send

from src.web import errors


def is_api_path(path: str) -> bool:
    """True for ``/api`` and everything below it."""
    return path == "/api" or path.startswith("/api/")


class SiteMiddleware:
    """ASGI wrapper: ``/api`` goes to the API, everything else to the files.

    Files are served read-only from ``web_dir`` (``index.html`` for folders).
    Errors for file requests (not found, wrong method) use the same JSON error
    envelope as the API.
    """

    def __init__(self, app: ASGIApp, web_dir: Union[str, Path]) -> None:
        self.app = app
        self._files = StaticFiles(directory=str(web_dir), html=True)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or is_api_path(scope["path"]):
            await self.app(scope, receive, send)
            return
        try:
            await self._files(scope, receive, send)
        except StarletteHTTPException as exc:
            status, body = errors.http_status_response(exc.status_code)
            headers = dict(exc.headers or {})
            headers["X-Content-Type-Options"] = "nosniff"
            await JSONResponse(body, status_code=status, headers=headers)(scope, receive, send)
