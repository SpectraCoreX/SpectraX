"""MediaMTX HTTP auth callback (``POST /internal/mediamtx-auth``) and its config."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from spectrax.credentials import get_credentials
from tests.conftest import create_test_app

pytestmark = pytest.mark.api

URL = "/internal/mediamtx-auth"
LOOPBACK = ("127.0.0.1", 50000)
CAM = "video/camera-1"  # the default camera (constants.DEFAULT_PATHS)


@pytest.fixture
def app():
    return create_test_app()


@pytest.fixture
def creds(app):
    return get_credentials(app.state.secrets)


def _ask(app, user, password, action, *, client=LOOPBACK, path=CAM, **extra):
    body = {
        "user": user,
        "password": password,
        "ip": "192.0.2.10",
        "action": action,
        "path": path,
        "protocol": "rtsp",
        "id": "abc",
        "query": "",
        **extra,
    }
    with TestClient(app, client=client) as c:
        return c.post(URL, json=body)


def test_publisher_may_publish_only(app, creds):
    user, pw = creds["publish_user"], creds["publish_pass"]
    assert _ask(app, user, pw, "publish").status_code == 200
    for action in ("read", "playback"):
        assert _ask(app, user, pw, action).status_code == 401, action


def test_viewer_may_read_not_publish(app, creds):
    user, pw = creds["read_user"], creds["read_pass"]
    assert _ask(app, user, pw, "read").status_code == 200
    assert _ask(app, user, pw, "playback").status_code == 200
    assert _ask(app, user, pw, "publish").status_code == 401


def test_wrong_password_denied(app, creds):
    assert _ask(app, creds["publish_user"], "nope", "publish").status_code == 401
    assert _ask(app, creds["read_user"], creds["publish_pass"], "read").status_code == 401


def test_empty_credentials_get_401_so_mediamtx_challenges(app):
    assert _ask(app, "", "", "read").status_code == 401


@pytest.mark.parametrize("action", ["api", "metrics", "pprof"])
def test_admin_actions_denied_even_for_publisher(app, creds, action):
    assert _ask(app, creds["publish_user"], creds["publish_pass"], action).status_code == 401


def test_unconfigured_path_denied(app, creds):
    r = _ask(app, creds["publish_user"], creds["publish_pass"], "publish", path="other")
    assert r.status_code == 401


def test_extra_fields_from_newer_mediamtx_are_ignored(app, creds):
    r = _ask(app, creds["read_user"], creds["read_pass"], "read", token="")
    assert r.status_code == 200


@pytest.mark.parametrize("peer", [("192.168.1.20", 50000), ("testclient", 50000)])
def test_non_loopback_peer_forbidden_with_valid_credentials(app, creds, peer):
    r = _ask(app, creds["publish_user"], creds["publish_pass"], "publish", client=peer)
    assert r.status_code == 403


def test_non_loopback_forbidden_even_with_admin_session(app, creds):
    with TestClient(app, client=("192.168.1.20", 50000)) as c:
        r = c.post("/api/v1/auth/login", json={"password": "test-password-123"})
        assert r.status_code == 200
        body = {"user": creds["read_user"], "password": creds["read_pass"],
                "action": "read", "path": CAM}
        assert c.post(URL, json=body).status_code == 403


def test_non_loopback_forbidden_when_auth_middleware_disabled(creds):
    app = create_test_app(with_auth=False)
    c = get_credentials(app.state.secrets)
    r = _ask(app, c["read_user"], c["read_pass"], "read", client=("10.0.0.5", 1))
    assert r.status_code == 403


def test_ipv6_loopback_needs_no_session(app, creds):
    r = _ask(app, creds["read_user"], creds["read_pass"], "read", client=("::1", 50000))
    assert r.status_code == 200


def test_x_forwarded_for_is_ignored(app, creds):
    body = {"user": creds["read_user"], "password": creds["read_pass"],
            "action": "read", "path": CAM}
    with TestClient(app, client=("192.168.1.20", 50000)) as c:
        r = c.post(URL, json=body, headers={"X-Forwarded-For": "127.0.0.1"})
    assert r.status_code == 403


def test_callback_not_in_openapi(app):
    assert URL not in app.openapi()["paths"]


def test_denial_log_has_no_password(app, creds, caplog):
    caplog.set_level("INFO", logger="spectrax.mediamtx_auth")
    _ask(app, creds["read_user"], "wrong-password-XYZ", "publish")
    assert "wrong-password-XYZ" not in caplog.text
    assert creds["read_user"] in caplog.text and "publish" in caplog.text


@pytest.mark.parametrize("path, camera", [(CAM, "known"), ("video/typo", "unknown")])
def test_denial_log_names_path_and_whether_camera_is_known(app, creds, caplog, path, camera):
    caplog.set_level("INFO", logger="spectrax.mediamtx_auth")
    r = _ask(
        app, creds["read_user"], "wrong-password-XYZ", "read", path=path, query="token=query-XYZ"
    )
    assert r.status_code == 401
    assert r.content == b""
    assert f"action=read path={path!r} camera={camera}" in caplog.text
    assert "wrong-password-XYZ" not in caplog.text
    assert "query-XYZ" not in caplog.text


def test_denial_log_escapes_newline_in_path(app, creds, caplog):
    caplog.set_level("INFO", logger="spectrax.mediamtx_auth")
    path = "x\nMediaMTX auth denied: forged"
    assert _ask(app, creds["read_user"], "nope", "read", path=path).status_code == 401
    [record] = [r for r in caplog.records if r.name == "spectrax.mediamtx_auth"]
    assert "\n" not in record.getMessage()
    assert repr(path) in record.getMessage()
