"""Route map: what the app serves, what needs a login, and which old routes are gone."""

from __future__ import annotations

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from spectrax import credentials as creds_mod
from spectrax.auth_gate import is_public_path
from spectrax.recording.db import RecordingsAPI
from tests.conftest import create_test_app

pytestmark = pytest.mark.api

# Un-versioned routes that the old dashboard used.
REMOVED = [
    ("POST", "/auth/login"),
    ("POST", "/auth/logout"),
    ("POST", "/auth/verify"),
    ("GET", "/recordings.html"),
    ("GET", "/status"),
    ("GET", "/feeds"),
    ("GET", "/video/stream"),
    ("GET", "/video/jpeg/cam1"),
    ("GET", "/api/recordings"),
    ("GET", "/api/recordings/stats"),
    ("GET", "/api/recordings/1"),
    ("DELETE", "/api/recordings/1"),
    ("GET", "/api/alerts"),
    ("GET", "/api/stats/objects"),
    ("GET", "/api/stats/times"),
    ("GET", "/api/streams"),
    ("GET", "/recordings/clip.mp4"),
]


@pytest.fixture
def admin_client(api_client):
    raw = creds_mod.create_api_key(api_client.app.state.secrets, "admin", scope="admin")
    api_client.headers["Authorization"] = f"Bearer {raw}"
    return api_client


@pytest.mark.parametrize(("method", "path"), REMOVED)
def test_removed_route_is_gone(admin_client, method, path):
    assert admin_client.request(method, path).status_code == 404


@pytest.mark.parametrize(("method", "path"), REMOVED)
def test_removed_route_still_needs_a_login_first(unauthenticated_client, method, path):
    r = unauthenticated_client.request(method, path)
    assert (r.status_code, r.json()) == (401, {"detail": "Authentication required"})


def test_every_route_is_v1_the_callback_or_docs(api_client):
    paths = {route.path for route in api_client.app.routes}
    assert {path for path in paths if not path.startswith("/api/v1/")} == {
        "/internal/mediamtx-auth",
        "/docs",
        "/docs/oauth2-redirect",
        "/redoc",
        "/openapi.json",
    }


@pytest.mark.parametrize("enable_auth", [True, False])
def test_every_v1_route_except_login_needs_auth(enable_auth):
    """With the middleware off, the route dependencies must still refuse."""
    app = create_test_app(with_auth=enable_auth)
    routes = [r for r in app.routes if isinstance(r, APIRoute) and r.path.startswith("/api/v1/")]
    assert len(routes) > 15
    open_routes = set()
    with TestClient(app) as client:
        for route in routes:
            path = route.path.replace("{recording_id}", "1").replace("{stream_id}", "cam1")
            for method in route.methods:
                if client.request(method, path).status_code != 401:
                    open_routes.add((method, route.path))
    assert open_routes == {("POST", "/api/v1/auth/login")}


@pytest.mark.parametrize(
    "path",
    [
        "/", "/index.html", "/live-feed/", "/recordings/", "/system-config/", "/login/index.txt",
        "/login/x", "/loginx", "/_next", "/favicon.icox", "/docs/x", "/redocx", "/auth/login",
        "/api/v1/auth/logout", "/api/v1/auth/login/", "/internal/mediamtx-auth",
    ],
)
def test_path_is_not_public(path):
    assert not is_public_path(path)


def test_no_cross_origin_access(api_client):
    """The dashboard is same-origin, so no origin gets CORS headers, not even our own."""
    for origin in ("http://localhost:8080", "http://127.0.0.1:8080", "http://evil.example"):
        for method in ("GET", "DELETE", "PATCH"):
            preflight = {"Origin": origin, "Access-Control-Request-Method": method}
            r = api_client.options("/api/v1/recordings", headers=preflight)
            assert r.status_code != 200
            assert not [name for name in r.headers if name.startswith("access-control-")]
        r = api_client.get("/api/v1/recordings", headers={"Origin": origin})
        assert not [name for name in r.headers if name.startswith("access-control-")]


def test_clip_is_served_only_from_the_recordings_directory(api_client, temp_dir, monkeypatch):
    inside = temp_dir / "recordings"
    (inside / "clip.mp4").write_bytes(b"fake-mp4")
    (inside / "notes.txt").write_text("nope")
    (temp_dir / "outside.mp4").write_bytes(b"secret")
    (inside / "link.mp4").symlink_to(temp_dir / "outside.mp4")

    def fetch(path):
        row = {"file_path": str(path)}
        monkeypatch.setattr(RecordingsAPI, "get_recording_by_id", lambda self, _id: row)
        return api_client.get("/api/v1/recordings/1/video")

    r = fetch(inside / "clip.mp4")
    assert (r.status_code, r.content) == (200, b"fake-mp4")
    for path, status in [
        (temp_dir / "outside.mp4", 403),
        (f"{inside}/../outside.mp4", 403),
        (inside / "link.mp4", 403),
        (inside / "notes.txt", 403),
        (inside / "missing.mp4", 404),
    ]:
        r = fetch(path)
        assert r.status_code == status, path
        assert str(temp_dir) not in r.text
