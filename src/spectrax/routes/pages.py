"""The dashboard: a static export built from the UI repository, in ``spectrax/web/``.

``scripts/build_dashboard.sh`` creates that directory. ``AuthMiddleware`` decides who may
read a page; see ``is_public_path``.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import re
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from starlette.types import Receive, Scope, Send

from spectrax.api.errors import is_v1_path
from spectrax.auth_gate import wants_html

logger = logging.getLogger(__name__)

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
HASHED_ASSETS = "/_next/static/"  # file names change with their content
NO_CACHE = {"Cache-Control": "no-cache"}
INLINE_SCRIPT = re.compile(rb"<script(?![^>]*\ssrc=)[^>]*>(.*?)</script>", re.DOTALL)

MISSING_BUILD = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>SpectraX</title></head>
<body><h1>The dashboard is not installed</h1>
<p>This copy of SpectraX has no dashboard files. Cameras, recording and the API still work.</p>
<p>Reinstall SpectraX, or build the dashboard with <code>scripts/build_dashboard.sh</code>
and restart.</p></body></html>
"""


def _content_security_policy(html: bytes) -> str:
    """Policy that allows this page's own inline scripts, by hash, and no others."""
    digests = [hashlib.sha256(script).digest() for script in INLINE_SCRIPT.findall(html)]
    hashes = "".join(f" 'sha256-{base64.b64encode(digest).decode()}'" for digest in digests)
    return (
        f"default-src 'self'; script-src 'self'{hashes}; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
        "form-action 'self'"
    )


class Dashboard:
    """ASGI app that answers what no route matched.

    Files are listed once, at startup, and a request must match a listed path exactly, so
    ``..`` and directories never reach the file system.
    """

    def __init__(self, app: FastAPI):
        self._not_found = app.router.not_found
        self._files = {
            "/" + path.relative_to(WEB_DIR).as_posix(): path
            for path in WEB_DIR.rglob("*")
            if path.is_file()
        }
        self._policies = {
            path: _content_security_policy(path.read_bytes())
            for path in self._files.values()
            if path.suffix == ".html"
        }
        if "/index.html" not in self._files:
            logger.error(
                "No dashboard files in %s: only the API works. "
                "Reinstall SpectraX or run scripts/build_dashboard.sh.", WEB_DIR
            )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope["method"] not in ("GET", "HEAD")
            or is_v1_path(scope["path"])
        ):
            await self._not_found(scope, receive, send)
            return
        response = self._respond(Request(scope))
        if response is None:
            await self._not_found(scope, receive, send)
            return
        await response(scope, receive, send)

    def _respond(self, request: Request) -> Response | None:
        path = request.scope["path"]
        if "/index.html" not in self._files:
            if wants_html(request):
                return HTMLResponse(MISSING_BUILD, status_code=503, headers=NO_CACHE)
            return None
        file = self._files.get(f"{path}index.html" if path.endswith("/") else path)
        if file is not None:
            return self._file_response(file, cached=path.startswith(HASHED_ASSETS))
        if f"{path}/index.html" in self._files:
            query = request.scope["query_string"].decode("latin-1")
            url = f"{path}/?{query}" if query else f"{path}/"
            return RedirectResponse(url, headers=NO_CACHE)
        page = self._files.get("/404.html")
        return self._file_response(page, status_code=404) if page else None

    def _file_response(self, file: Path, *, status_code: int = 200, cached: bool = False):
        headers = (
            {"Cache-Control": "public, max-age=31536000, immutable"} if cached else dict(NO_CACHE)
        )
        if file in self._policies:
            headers["Content-Security-Policy"] = self._policies[file]
        return FileResponse(file, status_code=status_code, headers=headers)
