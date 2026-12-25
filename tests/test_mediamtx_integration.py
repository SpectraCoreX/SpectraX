"""Real MediaMTX delegating RTSP auth to the core's /internal/mediamtx-auth."""

from __future__ import annotations

import base64
import shutil
import socket
import subprocess
import threading
import time

import pytest
import uvicorn
import yaml

from spectrax.config import create_config
from spectrax.credentials import get_credentials
from tests.conftest import create_test_app

pytestmark = [
    pytest.mark.requires_mediamtx,
    pytest.mark.integration,
    pytest.mark.skipif(shutil.which("mediamtx") is None, reason="mediamtx not on PATH"),
]

CAM = "video/camera-1"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_port(port: int, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return
        except OSError:
            time.sleep(0.05)
    raise TimeoutError(f"port {port} never opened")


def _describe(port: int, auth: str | None = None) -> str:
    lines = [f"DESCRIBE rtsp://127.0.0.1:{port}/{CAM} RTSP/1.0", "CSeq: 1"]
    if auth:
        lines.append(f"Authorization: Basic {base64.b64encode(auth.encode()).decode()}")
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
        return s.recv(4096).decode(errors="replace")


def test_camera_connecting_during_startup_is_not_refused(tmp_path):
    """After a refusal some camera apps give up, so the auth check must wait for the core."""
    from spectrax.cli import _listen

    app = create_test_app()
    core_port, rtsp_port = _free_port(), _free_port()
    cfg = create_config("127.0.0.1", [CAM], core_port)
    cfg.update(rtspAddress=f"127.0.0.1:{rtsp_port}", hls=False)
    cfg_path = tmp_path / "mediamtx.yml"
    cfg_path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    creds = get_credentials(app.state.secrets)
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))

    with _listen("127.0.0.1", core_port) as sock:
        proc = subprocess.Popen(
            ["mediamtx", str(cfg_path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        try:
            _wait_port(rtsp_port)
            slow_start = threading.Timer(1.0, thread.start)
            slow_start.start()
            reply = _describe(rtsp_port, f"{creds['read_user']}:{creds['read_pass']}")
            slow_start.join()
        finally:
            proc.terminate()
            proc.wait(timeout=5)
            server.should_exit = True
            thread.join(timeout=5)
    assert "404" in reply.splitlines()[0]  # allowed; nobody publishes


@pytest.fixture
def stack(tmp_path):
    app = create_test_app()
    core_port, rtsp_port = _free_port(), _free_port()
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=core_port, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    _wait_port(core_port)

    cfg = create_config("127.0.0.1", [CAM], core_port)
    cfg.update(rtspAddress=f"127.0.0.1:{rtsp_port}", hls=False)
    cfg_path = tmp_path / "mediamtx.yml"
    cfg_path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    proc = subprocess.Popen(
        ["mediamtx", str(cfg_path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    try:
        _wait_port(rtsp_port)
        yield get_credentials(app.state.secrets), rtsp_port
    finally:
        proc.terminate()
        proc.wait(timeout=5)
        server.should_exit = True
        thread.join(timeout=5)


def test_rtsp_auth_goes_through_core_callback(stack, caplog):
    creds, rtsp_port = stack
    caplog.set_level("INFO", logger="spectrax.mediamtx_auth")

    anonymous = _describe(rtsp_port)
    assert anonymous.startswith("RTSP/1.0 401"), anonymous
    assert "WWW-Authenticate: Basic" in anonymous  # challenged, not hard-denied

    wrong = _describe(rtsp_port, f"{creds['read_user']}:wrong")
    assert wrong.startswith("RTSP/1.0 401"), wrong

    # Valid viewer passes auth; nobody is publishing, so MediaMTX answers 404.
    ok = _describe(rtsp_port, f"{creds['read_user']}:{creds['read_pass']}")
    assert ok.startswith("RTSP/1.0 404"), ok
    assert "action=read" in caplog.text  # the denials above came from the core
