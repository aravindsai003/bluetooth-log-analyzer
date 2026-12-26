"""Serve the web app's static files next to the API, from the same server.

Why a wrapper and not ``app.mount("/", StaticFiles(...))``: a mount at ``/``
matches every path, including ``/api/...`` requests that FastAPI would answer
with ``405 method_not_allowed`` (a ``GET`` on the POST-only ``/api/analyze``).
A mount would turn those into ``404``. This wrapper sends every ``/api`` path
straight to the API, untouched, and only other paths to the files, so the API's
documented behaviour is identical with or without the site.

Which files are public: a static server that is pointed at a folder serves *everything in it*.
The repository's ``web/`` folder also holds tests, hand-off notes, a component-kit demo, a fixture
generator and READMEs, none of which the app loads. ``SiteRules`` is an allowlist of path patterns;
a path that matches none of them is answered with the same ``404`` as a file that does not exist.
The launcher passes ``PUBLIC_SITE_RULES`` (the real app's files); without rules every file in the
folder is served, which is what the generic tests of this layer rely on.
"""

import re
from pathlib import Path
from typing import Iterable, Optional, Union

from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import JSONResponse
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Receive, Scope, Send

from src.web import errors


def is_api_path(path: str) -> bool:
    """True for ``/api`` and everything below it."""
    return path == "/api" or path.startswith("/api/")


class SiteRules:
    """An allowlist of public paths.

    A request path is public only if it matches one of the patterns *completely* (``fullmatch``),
    so there is no partial or prefix match to slip past. The path is matched as the server sees it
    (already percent-decoded), exactly and case-sensitively: ``/CSS/a.css`` is not ``/css/a.css``,
    whatever the file system underneath would do.

    Args:
        patterns: Regular expressions for whole paths, each starting with ``/``.

    Raises:
        ValueError: If a pattern does not start with ``/``, or is empty.
    """

    def __init__(self, patterns: Iterable[str]) -> None:
        compiled = []
        for pattern in patterns:
            if not pattern.startswith("/"):
                raise ValueError(f"site pattern {pattern!r} must start with '/'")
            compiled.append(re.compile(pattern))
        if not compiled:
            raise ValueError("site rules need at least one pattern (none would serve nothing)")
        self._patterns = tuple(compiled)

    def allows(self, path: str) -> bool:
        """True if ``path`` is a public file or folder path."""
        return any(pattern.fullmatch(path) for pattern in self._patterns)


def route_path(scope: Scope) -> str:
    """The request path below ``root_path``, read the way ``StaticFiles`` reads it.

    A server started with a ``root_path`` (the app mounted under a URL prefix) reports the full
    path, prefix included. The rules are written for the path inside the app, so strip the prefix
    first; otherwise every file would look "not public" under a prefix.
    """
    path = scope["path"]
    root = scope.get("root_path", "")
    if not root or not path.startswith(root):
        return path
    if path == root:
        return "/"
    return path[len(root):] if path[len(root)] == "/" else path


# One file name: letters, digits, dot, underscore, hyphen; never a leading dot (no hidden files)
# and never a slash, so a pattern built from it cannot match a path that leaves its folder.
_NAME = r"(?!\.)[A-Za-z0-9._-]+"

# What the web app (web/index.html) actually loads, and nothing else:
#   the page; its style sheets; its scripts (one level of sub-folder for components);
#   the vendored chart library and its licence; the font and its licence; and the bundled demo
#   fixtures (the app starts in demo mode unless it is opened with ?mode=live).
# Not public on purpose: web/tests, web/docs, web/dev, web/css/kit (component demo), *.md notes.
# When the app gains a new kind of asset (an image, an icon), add its pattern here; a test fails
# until every file the app loads is public, and another fails if a file the app does not load is.
PUBLIC_SITE_PATTERNS = (
    r"/",
    r"/index\.html",
    rf"/css/{_NAME}\.css",
    rf"/js/(?:components/)?{_NAME}\.js",
    rf"/vendor/{_NAME}\.js",
    rf"/vendor/{_NAME}\.md",
    rf"/vendor/fonts/{_NAME}\.(?:woff2|txt)",
    rf"/mock/{_NAME}\.(?:json|md)",
)

PUBLIC_SITE_RULES = SiteRules(PUBLIC_SITE_PATTERNS)


class SiteMiddleware:
    """ASGI wrapper: ``/api`` goes to the API, everything else to the files.

    Files are served read-only from ``web_dir`` (``index.html`` for folders), limited to ``rules``
    when given. Errors for file requests (not found, not public, wrong method) use the same JSON
    error envelope as the API; a path that is not public looks exactly like one that is missing.
    """

    def __init__(
        self, app: ASGIApp, web_dir: Union[str, Path], rules: Optional[SiteRules] = None
    ) -> None:
        self.app = app
        self._rules = rules
        self._files = StaticFiles(directory=str(web_dir), html=True)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or is_api_path(scope["path"]):
            await self.app(scope, receive, send)
            return
        try:
            if self._rules is not None and not self._rules.allows(route_path(scope)):
                raise StarletteHTTPException(404)
            await self._files(scope, receive, send)
        except StarletteHTTPException as exc:
            status, body = errors.http_status_response(exc.status_code)
            headers = dict(exc.headers or {})
            headers["X-Content-Type-Options"] = "nosniff"
            await JSONResponse(body, status_code=status, headers=headers)(scope, receive, send)
