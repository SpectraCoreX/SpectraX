"""Credential management for stream (MediaMTX) and API (dashboard) secrets.

Every function takes the :class:`~spectrax.secrets.SecretsStore` explicitly:
the request path reads it from ``app.state.secrets``; the CLI builds one
with :func:`~spectrax.secrets.select_secrets_store`.
"""

from __future__ import annotations

import json
import re
import secrets
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from .secrets import (
    LABEL_ADMIN_HASH,
    LABEL_API_KEYS,
    LABEL_PUBLISHER,
    LABEL_SESSION_KEY,
    LABEL_VIEWER,
    KNOWN_LABELS,
    SecretsStore,
)

ALL_SECRET_LABELS = KNOWN_LABELS


def rand_secret() -> str:
    """Return a 32-char, URL-safe random secret."""
    return secrets.token_urlsafe(24)


def get_secret(store: SecretsStore, label: str) -> str:
    """Fetch or generate a secret stored in the active store."""
    secret = store.get(label)
    if not secret:
        secret = rand_secret()
        store.set(label, secret)
    return secret


def get_credentials(store: SecretsStore) -> Dict[str, str]:
    """Return publisher and viewer stream credentials (MediaMTX)."""
    return {
        "publish_user": "publisher",
        "publish_pass": get_secret(store, LABEL_PUBLISHER),
        "read_user": "viewer",
        "read_pass": get_secret(store, LABEL_VIEWER),
    }


def reset_creds(store: SecretsStore) -> None:
    """Clear all stored secrets (stream + API + session)."""
    for label in ALL_SECRET_LABELS:
        store.delete(label)


def get_or_create_session_signing_key(store: SecretsStore) -> str:
    """Return the session cookie signing key, generating once if missing."""
    existing = store.get(LABEL_SESSION_KEY)
    if existing:
        return existing
    key = secrets.token_urlsafe(32)
    store.set(LABEL_SESSION_KEY, key)
    return key


def hash_password(password: str) -> str:
    """Hash a password with argon2."""
    from argon2 import PasswordHasher

    return PasswordHasher().hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """Verify password against argon2 hash. Never raises for bad password."""
    from argon2 import PasswordHasher
    from argon2.exceptions import InvalidHashError, VerifyMismatchError

    try:
        return PasswordHasher().verify(password_hash, password)
    except (VerifyMismatchError, InvalidHashError):
        return False


def validate_admin_password(password: str) -> None:
    """Raise ValueError if the dashboard password is too short."""
    if not password or len(password) < 8:
        raise ValueError("Admin password must be at least 8 characters")


def set_admin_password(store: SecretsStore, password: str) -> None:
    """Store argon2 hash of the admin dashboard password and end browser sessions."""
    validate_admin_password(password)
    store.set(LABEL_ADMIN_HASH, hash_password(password))
    # A new signing key invalidates every session cookie signed with the old one.
    store.set(LABEL_SESSION_KEY, secrets.token_urlsafe(32))


def validate_stream_password(password: str) -> None:
    """Raise ValueError unless RTSP clients can carry this stream password.

    FFmpeg cuts the ``user:password`` part of a URL at 127 bytes. 40 characters
    fit even when percent-encoding makes each one three bytes long. MediaMTX
    rejects RTSP logins whose password contains a colon, encoded or not.
    """
    if not re.fullmatch(r"[!-9;-~]{8,40}", password):
        raise ValueError(
            "Stream password must be 8 to 40 characters: "
            "unaccented letters, digits and symbols, but no spaces or colons"
        )


def set_stream_password(store: SecretsStore, label: str, password: str) -> None:
    """Replace the publisher or viewer stream password."""
    if label not in (LABEL_PUBLISHER, LABEL_VIEWER):
        raise ValueError(f"Not a stream credential: {label}")
    validate_stream_password(password)
    store.set(label, password)


def get_admin_password_hash(store: SecretsStore) -> Optional[str]:
    """Return admin password hash, or None if not configured."""
    return store.get(LABEL_ADMIN_HASH)


def verify_admin_password(store: SecretsStore, password: str) -> bool:
    """Check password against stored admin hash. False if unset or wrong."""
    stored = get_admin_password_hash(store)
    if not stored:
        return False
    return verify_password(password, stored)


def _load_api_keys(store: SecretsStore) -> List[Dict[str, Any]]:
    raw = store.get(LABEL_API_KEYS)
    if not raw:
        return []
    try:
        data = json.loads(raw)
        if isinstance(data, list):
            return data
    except json.JSONDecodeError:
        pass
    return []


def _save_api_keys(store: SecretsStore, entries: List[Dict[str, Any]]) -> None:
    store.set(LABEL_API_KEYS, json.dumps(entries))


def create_api_key(store: SecretsStore, name: str, scope: str = "read") -> str:
    """Create an API key. Returns the raw key once (sx_...). Stores only the hash."""
    if scope not in ("read", "admin"):
        raise ValueError("scope must be 'read' or 'admin'")
    from .auth_gate import hash_api_key

    raw = "sx_" + secrets.token_urlsafe(32)
    entry = {
        "id": str(uuid.uuid4()),
        "name": name,
        "hash": hash_api_key(raw),
        "scope": scope,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "revoked_at": None,
    }
    entries = _load_api_keys(store)
    entries.append(entry)
    _save_api_keys(store, entries)
    return raw


def list_api_keys(store: SecretsStore, include_revoked: bool = False) -> List[Dict[str, Any]]:
    """List API key metadata (never includes raw secrets)."""
    entries = _load_api_keys(store)
    if include_revoked:
        return list(entries)
    return [e for e in entries if not e.get("revoked_at")]


def revoke_api_key(store: SecretsStore, key_id: str) -> bool:
    """Revoke an API key by id. Returns True if found."""
    entries = _load_api_keys(store)
    found = False
    now = datetime.now(timezone.utc).isoformat()
    for entry in entries:
        if entry.get("id") == key_id or entry.get("name") == key_id:
            if not entry.get("revoked_at"):
                entry["revoked_at"] = now
            found = True
    if found:
        _save_api_keys(store, entries)
    return found

