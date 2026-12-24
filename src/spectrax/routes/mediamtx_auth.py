"""MediaMTX HTTP auth callback (``authMethod: http``).

MediaMTX POSTs every publish/read attempt here; a 2xx allows it, anything else
denies it. When the client sent no credentials MediaMTX turns a denial into an
auth challenge, so empty-credential probes get the same 401.

Reachable only from a loopback TCP peer: ``AuthMiddleware`` returns 403 for
any other peer before session/bearer auth, and the handler re-checks so the
route stays closed when the middleware is disabled.
"""

from __future__ import annotations

import logging
import secrets
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel

from spectrax.api.deps import get_secrets, get_settings
from spectrax.auth_gate import MEDIAMTX_AUTH_PATH, is_loopback_peer
from spectrax.credentials import get_credentials
from spectrax.secrets import SecretsStore

router = APIRouter()

logger = logging.getLogger("spectrax.mediamtx_auth")


class MediaMTXAuthRequest(BaseModel):
    """Body MediaMTX sends (extra fields from newer versions are ignored)."""

    user: str = ""
    password: str = ""
    ip: str = ""
    action: str
    path: str = ""
    protocol: str = ""
    id: str | None = None
    query: str = ""


def _matches(user: str, password: str, want_user: str, want_pass: str) -> bool:
    user_ok = secrets.compare_digest(user.encode(), want_user.encode())
    pass_ok = secrets.compare_digest(password.encode(), want_pass.encode())
    return user_ok and pass_ok


@router.post(MEDIAMTX_AUTH_PATH, include_in_schema=False)
async def mediamtx_auth(
    body: MediaMTXAuthRequest,
    request: Request,
    store: SecretsStore = Depends(get_secrets),
    settings: Any = Depends(get_settings),
) -> Response:
    """Allow publish for the publisher, read/playback for the viewer."""
    if not is_loopback_peer(request):
        raise HTTPException(status_code=403, detail="Forbidden")

    creds = get_credentials(store)
    is_publisher = _matches(body.user, body.password, creds["publish_user"], creds["publish_pass"])
    is_viewer = _matches(body.user, body.password, creds["read_user"], creds["read_pass"])
    allowed = body.path in settings.cameras and (
        (body.action == "publish" and is_publisher)
        or (body.action in ("read", "playback") and is_viewer)
    )
    if allowed:
        return Response(status_code=200)
    logger.info(
        "MediaMTX auth denied: user=%r ip=%s action=%s path=%r camera=%s",
        body.user,
        body.ip,
        body.action,
        body.path,
        "known" if body.path in settings.cameras else "unknown",
    )
    return Response(status_code=401)
