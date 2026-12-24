"""API authentication: signed session cookies and bearer API keys.

Request-scoped state comes from ``app.state`` (set by ``create_app``):
``secrets`` (SecretsStore), ``session_signing_key`` (optional override),
``secure_cookies`` and ``login_attempts`` (rate-limit dict). Browser clients
use HttpOnly session cookies so MJPEG <img> tags work without Authorization
headers. Machine clients use
Authorization: Bearer sx_<token>.
"""

from __future__ import annotations

import hashlib
import ipaddress
import logging
import secrets
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional
from urllib.parse import quote

from fastapi import HTTPException, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from starlette.middleware.base import BaseHTTPMiddleware

from . import credentials as creds_mod
from .api.errors import error_response, is_v1_path
from .secrets import SecretsStore

logger = logging.getLogger(__name__)

COOKIE_NAME = "spectrax_session"
SESSION_MAX_AGE = 60 * 60 * 12  # 12 hours
LOGIN_RATE_LIMIT = 10  # attempts
LOGIN_RATE_WINDOW = 60  # seconds

# Paths that do not require authentication
PUBLIC_PATHS = frozenset({
    "/api/v1/auth/login",
    "/login",
    "/login/",
    "/favicon.ico",
    "/docs",
    "/docs/oauth2-redirect",
    "/openapi.json",
    "/redoc",
})
# Scripts, styles and fonts of the dashboard, which the login page needs
PUBLIC_ASSETS = "/_next/"

# MediaMTX auth callback: loopback peers only, no session/bearer (routes/mediamtx_auth.py)
MEDIAMTX_AUTH_PATH = "/internal/mediamtx-auth"

# Per-app login rate-limit state (``app.state.login_attempts``):
# client key -> attempt timestamps. ponytail: in-process only, resets on restart.
LoginAttempts = dict[str, list[float]]


@dataclass(frozen=True)
class AuthPrincipal:
    """Authenticated caller."""

    subject: str  # "admin" or api key id/name
    scope: str  # "read" | "admin"
    via: str  # "session" | "bearer"


def _get_signing_key(request: Request) -> str:
    override = getattr(request.app.state, "session_signing_key", None)
    if override is not None:
        return override
    return creds_mod.get_or_create_session_signing_key(request.app.state.secrets)


def _serializer(request: Request) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(_get_signing_key(request), salt="spectrax-session-v1")


def create_session_token(request: Request, scope: str = "admin") -> str:
    """Create a signed session payload for the dashboard admin."""
    return _serializer(request).dumps({"sub": "admin", "scope": scope})


def read_session_token(request: Request, token: str) -> Optional[dict[str, Any]]:
    """Validate and decode a session token. Returns None if invalid/expired."""
    try:
        return _serializer(request).loads(token, max_age=SESSION_MAX_AGE)
    except (BadSignature, SignatureExpired):
        return None


def hash_api_key(raw_key: str) -> str:
    """SHA-256 hex digest of a raw API key."""
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def verify_api_key(store: SecretsStore, raw_key: str) -> Optional[AuthPrincipal]:
    """Look up a bearer key against the stored blob. Constant-time compare."""
    entries = creds_mod.list_api_keys(store, include_revoked=True)
    candidate = hash_api_key(raw_key)
    for entry in entries:
        stored = entry.get("hash", "")
        if not stored:
            continue
        if secrets.compare_digest(candidate, stored):
            if entry.get("revoked_at"):
                return None
            scope = entry.get("scope", "read")
            if scope not in ("read", "admin"):
                scope = "read"
            return AuthPrincipal(
                subject=entry.get("name") or entry.get("id", "apikey"),
                scope=scope,
                via="bearer",
            )
    return None


def authenticate_request(request: Request) -> Optional[AuthPrincipal]:
    """Resolve principal from Bearer header or session cookie."""
    auth_header = request.headers.get("Authorization") or ""
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        if token:
            principal = verify_api_key(request.app.state.secrets, token)
            if principal is not None:
                return principal
            # Invalid bearer — do not fall through to cookie (explicit auth attempt)
            return None

    cookie = request.cookies.get(COOKIE_NAME)
    if cookie:
        payload = read_session_token(request, cookie)
        if payload and payload.get("sub"):
            scope = payload.get("scope", "admin")
            if scope not in ("read", "admin"):
                scope = "read"
            return AuthPrincipal(
                subject=str(payload["sub"]),
                scope=scope,
                via="session",
            )
    return None


def require_scope(principal: Optional[AuthPrincipal], needed: str) -> AuthPrincipal:
    """Raise 401/403 if principal missing or under-scoped."""
    if principal is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    if needed == "admin" and principal.scope != "admin":
        raise HTTPException(status_code=403, detail="Admin scope required")
    return principal


def check_login_rate_limit(attempts_by_client: LoginAttempts, client_key: str) -> None:
    """Raise 429 if client has exceeded login attempt budget."""
    now = time.time()
    window_start = now - LOGIN_RATE_WINDOW
    attempts = [t for t in attempts_by_client.get(client_key, []) if t >= window_start]
    attempts_by_client[client_key] = attempts
    if len(attempts) >= LOGIN_RATE_LIMIT:
        raise HTTPException(status_code=429, detail="Too many login attempts")


def record_login_attempt(attempts_by_client: LoginAttempts, client_key: str) -> None:
    """Record a failed login attempt for rate limiting."""
    now = time.time()
    attempts = attempts_by_client.setdefault(client_key, [])
    attempts.append(now)


def clear_login_attempts(attempts_by_client: LoginAttempts, client_key: str) -> None:
    """Clear rate-limit history after a successful login."""
    attempts_by_client.pop(client_key, None)


def cookie_secure_flag(request: Request) -> bool:
    """Whether Set-Cookie should include Secure."""
    # Explicit config flag via request app state if present
    flag = getattr(request.app.state, "secure_cookies", None)
    if flag is not None:
        return bool(flag)
    return request.url.scheme == "https"


def set_session_cookie(response: Response, token: str, request: Request) -> None:
    """Attach session cookie to a response."""
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="strict",
        secure=cookie_secure_flag(request),
        max_age=SESSION_MAX_AGE,
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    """Expire the session cookie."""
    response.delete_cookie(key=COOKIE_NAME, path="/")


def is_public_path(path: str) -> bool:
    """Return True if path may be accessed without auth."""
    return path in PUBLIC_PATHS or path.startswith(PUBLIC_ASSETS)


def is_loopback_peer(request: Request) -> bool:
    """True if the TCP peer is loopback. Never consults X-Forwarded-For."""
    host = request.client.host if request.client else ""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)  # ::ffff:127.0.0.1 on dual-stack sockets
    return (mapped or ip).is_loopback


def wants_html(request: Request) -> bool:
    """Heuristic: browser navigation wants HTML redirect to login."""
    accept = (request.headers.get("accept") or "").lower()
    if "text/html" in accept and "application/json" not in accept.split(",")[0]:
        return True
    # Every dashboard page has an address with a trailing slash
    return request.scope["path"].endswith("/")


def _login_redirect(request: Request) -> RedirectResponse:
    """Send a browser to the login page, which returns to ``next`` afterwards."""
    target = quote(request.scope["path"])
    if query := request.scope["query_string"].decode("latin-1"):
        target += f"?{query}"
    return RedirectResponse(
        f"/login/?next={quote(target, safe='')}",
        status_code=303,
        headers={"Cache-Control": "no-cache"},
    )


def _unauthorized(path: str, message: str) -> JSONResponse:
    """401 in the v1 error envelope, or FastAPI's ``detail`` shape elsewhere."""
    if is_v1_path(path):
        return error_response(401, message)
    return JSONResponse(status_code=401, content={"detail": message})


class AuthMiddleware(BaseHTTPMiddleware):
    """Reject unauthenticated requests except public auth/login routes."""

    async def dispatch(self, request: Request, call_next: Callable):
        # Not request.url.path: that is parsed from a URL that includes the Host header, so
        # it can differ from the path that is routed.
        path = request.scope["path"]
        if path == MEDIAMTX_AUTH_PATH:
            if not is_loopback_peer(request):
                return JSONResponse(status_code=403, content={"detail": "Forbidden"})
            return await call_next(request)
        if is_public_path(path):
            return await call_next(request)

        principal = authenticate_request(request)
        if principal is None:
            # Invalid bearer present
            auth_header = request.headers.get("Authorization") or ""
            if auth_header.lower().startswith("bearer "):
                return _unauthorized(path, "Invalid or revoked API key")
            if wants_html(request) and request.method == "GET" and not is_v1_path(path):
                return _login_redirect(request)
            return _unauthorized(path, "Authentication required")

        request.state.principal = principal
        return await call_next(request)


def get_principal(request: Request) -> Optional[AuthPrincipal]:
    """Read principal attached by middleware (or re-authenticate)."""
    principal = getattr(request.state, "principal", None)
    if principal is not None:
        return principal
    return authenticate_request(request)


async def require_read(request: Request) -> AuthPrincipal:
    """FastAPI dependency: any authenticated principal."""
    return require_scope(get_principal(request), "read")


async def require_admin(request: Request) -> AuthPrincipal:
    """FastAPI dependency: admin scope only."""
    return require_scope(get_principal(request), "admin")
