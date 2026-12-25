"""Runtime lifespan and MediaMTX process unit tests (no torch/MediaMTX binary)."""

from __future__ import annotations

import http.client
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import time
import types
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from spectrax import runtime
from spectrax.app import create_app
from spectrax.config import SpectraXSettings
from spectrax.credentials import create_api_key
from spectrax.runtime import build_viewer_rtsp_urls, make_production_lifespan
from spectrax.secrets import MemorySecretsStore


pytestmark = pytest.mark.unit


def test_build_viewer_rtsp_urls_rtsps():
    settings = SpectraXSettings(
        cameras=["video/cam1"],
        network={"bind": "127.0.0.1"},
        security={"use_tls": True},
    )
    creds = {
        "read_user": "viewer",
        "read_pass": "secret",
        "publish_user": "publisher",
        "publish_pass": "pub",
    }
    urls = build_viewer_rtsp_urls(settings, creds)
    assert len(urls) == 1
    assert urls[0].startswith("rtsps://viewer:secret@127.0.0.1:8322/video/cam1")


def test_build_viewer_rtsp_urls_plain():
    settings = SpectraXSettings(
        cameras=["video/a", "video/b"],
        network={"bind": "127.0.0.1"},
        security={"use_tls": False},
    )
    creds = {
        "read_user": "viewer",
        "read_pass": "x",
        "publish_user": "publisher",
        "publish_pass": "y",
    }
    urls = build_viewer_rtsp_urls(settings, creds)
    assert all(u.startswith("rtsp://") for u in urls)
    assert len(urls) == 2


def test_viewer_password_is_percent_encoded():
    from urllib.parse import unquote, urlsplit

    password = "p@s:s/w%r#d?&+"
    settings = SpectraXSettings(cameras=["video/cam1"])
    (url,) = build_viewer_rtsp_urls(settings, {"read_user": "viewer", "read_pass": password})
    parts = urlsplit(url)
    assert (parts.hostname, parts.port, parts.path) == ("127.0.0.1", 8322, "/video/cam1")
    assert unquote(parts.password) == password


def test_detector_masks_and_names_url_with_special_password():
    detector_mod = pytest.importorskip("spectrax.detection.detector")
    settings = SpectraXSettings(cameras=["video/cam1"])
    (url,) = build_viewer_rtsp_urls(
        settings, {"read_user": "viewer", "read_pass": "p@s:s/w%r#d?"}
    )
    detector = detector_mod.RTSPObjectDetector.__new__(detector_mod.RTSPObjectDetector)
    detector.source_url = url
    assert detector.get_name() == "cam1"
    assert detector._mask_credentials(url) == "rtsps://***:***@127.0.0.1:8322/video/cam1"


LOOPBACK = "rtsps://viewer:hunter2@127.0.0.1:8322/"


@pytest.mark.parametrize(
    ("url", "shown"),
    [
        # hand-written camera entries, as build_viewer_rtsp_urls puts them in the URL
        (LOOPBACK + "user:hunter2@host/a", "rtsps://***:***@127.0.0.1:8322/***"),
        (LOOPBACK + "u:hunter2%40h/a", "rtsps://***:***@127.0.0.1:8322/***"),
        (LOOPBACK + "rtsp://u:hunter2@h/a", "rtsps://***:***@127.0.0.1:8322/***"),
        (LOOPBACK + "cam?token=hunter2", "rtsps://***:***@127.0.0.1:8322/***"),
        # other sources
        ("user:hunter2@host/a", "***"),
        ("rtsp://user:hun/ter2@host/a", "rtsp://***/***"),
        ("rtsp://hunter2@host/a", "rtsp://***:***@host/a"),
        ("rtsp://host:554/a", "rtsp://host:554/a"),
    ],
)
def test_detector_source_never_shows_credentials(url, shown):
    detector_mod = pytest.importorskip("spectrax.detection.detector")
    detector = detector_mod.RTSPObjectDetector.__new__(detector_mod.RTSPObjectDetector)
    assert detector._mask_credentials(url) == shown


@pytest.mark.parametrize(
    ("bind", "host"),
    [("0.0.0.0", "127.0.0.1"), ("127.0.0.1", "127.0.0.1"), ("::", "[::1]"), ("::1", "[::1]")],
)
def test_detector_always_pulls_over_loopback(bind, host):
    """TLS verification is off for this hop, so the URL must never leave the machine."""
    settings = SpectraXSettings(cameras=["video/cam1"], network={"bind": bind})
    urls = build_viewer_rtsp_urls(settings, {"read_user": "viewer", "read_pass": "x"})
    assert urls == [f"rtsps://viewer:x@{host}:8322/video/cam1"]


@pytest.mark.parametrize("preset", [None, "rtsp_transport;udp"])
def test_loopback_capture_accepts_self_signed_cert(monkeypatch, preset):
    name = "OPENCV_FFMPEG_CAPTURE_OPTIONS"
    monkeypatch.setenv(name, preset or "")  # registers the restore on teardown
    if preset is None:
        monkeypatch.delenv(name)
    runtime.configure_loopback_capture()
    assert os.environ[name] == (preset or "rtsp_transport;tcp|tls_verify;0")


def test_lifespan_skips_mediamtx_and_detection(tmp_path):
    settings = SpectraXSettings(
        mediamtx={"managed": False},
        detection={"enabled": False},
        recording={"enabled": False, "recordings_dir": str(tmp_path)},
    )
    lifespan = make_production_lifespan(
        settings, manage_mediamtx=False, start_detection=False
    )
    app = create_app(
        settings=settings,
        secrets=MemorySecretsStore(),
        lifespan=lifespan,
        enable_auth=False,
    )
    with TestClient(app) as client:
        # login page public
        r = client.get("/login")
        assert r.status_code == 200
        # The event bus always runs, on the recordings DB.
        assert app.state.event_bus is not None
        key = create_api_key(app.state.secrets, "t", scope="read")
        r = client.get("/api/v1/events", headers={"Authorization": f"Bearer {key}"})
        assert r.json() == {"events": []}
    assert (tmp_path / "recordings.db").is_file()
    assert app.state.detector_manager is None
    assert app.state.event_bus is None


def test_mediamtx_launch_stop_mocked(tmp_path):
    from spectrax.mediamtx import process as mtx

    cfg = tmp_path / "mediamtx.yml"
    cfg.write_text("paths: {}\n")
    fake = MagicMock()
    fake.poll.return_value = None
    fake.pid = 12345
    with patch("spectrax.mediamtx.process.subprocess.Popen", return_value=fake) as popen:
        with patch("spectrax.mediamtx.process.check_installed"):
            with patch("spectrax.mediamtx.process.time.sleep"):
                proc = mtx.launch(cfg)
    assert proc is fake
    popen.assert_called_once()
    fake.poll.return_value = None
    mtx.stop(fake)
    fake.terminate.assert_called_once()


def test_mediamtx_output_cannot_block_the_process(tmp_path):
    """An undrained pipe froze MediaMTX after ~64 KB of logs."""
    from spectrax.mediamtx import process as mtx

    done = tmp_path / "done"
    fake_bin = tmp_path / "fake-mediamtx"
    fake_bin.write_text(
        f"#!{sys.executable}\n"
        "import pathlib, sys, time\n"
        "for s in (sys.stdout, sys.stderr):\n"
        "    s.write('x' * 300_000)\n"
        "    s.flush()\n"
        f"pathlib.Path({str(done)!r}).touch()\n"
        "time.sleep(30)\n"
    )
    fake_bin.chmod(0o755)
    cfg = tmp_path / "mediamtx.yml"
    cfg.write_text("paths: {}\n")
    proc = mtx.launch(cfg, binary_name=str(fake_bin))
    try:
        deadline = time.monotonic() + 5
        while not done.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert done.exists(), "process blocked writing its log output"
    finally:
        mtx.stop(proc)


def test_cli_help_has_serve_not_run_detect():
    from typer.testing import CliRunner

    from spectrax.cli import app

    runner = CliRunner()
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "serve" in result.output
    assert "doctor" in result.output
    # Hard-deleted
    assert " run " not in f" {result.output} " or "Commands" in result.output
    # More reliable: try invoke
    r2 = runner.invoke(app, ["run", "--help"])
    assert r2.exit_code != 0
    r3 = runner.invoke(app, ["detect", "--help"])
    assert r3.exit_code != 0


def test_cli_doctor_runs():
    from typer.testing import CliRunner

    from spectrax.cli import app

    runner = CliRunner()
    result = runner.invoke(app, ["doctor"])
    # may exit 1 if mediamtx missing — still should print Python OK
    assert "Python" in result.output


# --- TLS resolution ---------------------------------------------------------


def _tls_settings(**security):
    return SpectraXSettings(security={"use_tls": True, **security})


def test_resolve_tls_disabled_returns_none():
    settings = SpectraXSettings(security={"use_tls": False})
    assert runtime._resolve_tls_paths(settings) == (None, None)


def test_resolve_tls_configured_paths_missing_fails_fast(tmp_path):
    settings = _tls_settings(
        tls_key=str(tmp_path / "missing.key"), tls_cert=str(tmp_path / "missing.crt")
    )
    with pytest.raises(RuntimeError, match="missing.key"):
        runtime._resolve_tls_paths(settings)


def test_resolve_tls_configured_paths_present(tmp_path):
    key, cert = tmp_path / "k.key", tmp_path / "c.crt"
    key.write_text("k")
    cert.write_text("c")
    settings = _tls_settings(tls_key=str(key), tls_cert=str(cert))
    assert runtime._resolve_tls_paths(settings) == (str(key), str(cert))


@pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl not installed")
def test_resolve_tls_generates_default_cert(tmp_path, monkeypatch):
    key, cert = tmp_path / "server.key", tmp_path / "server.crt"
    monkeypatch.setattr(runtime, "default_tls_paths", lambda: (key, cert))
    assert runtime._resolve_tls_paths(_tls_settings()) == (str(key), str(cert))
    assert "BEGIN CERTIFICATE" in cert.read_text()
    assert stat.S_IMODE(key.stat().st_mode) == 0o600


def test_resolve_tls_generation_failure_raises(tmp_path, monkeypatch):
    key, cert = tmp_path / "server.key", tmp_path / "server.crt"
    monkeypatch.setattr(runtime, "default_tls_paths", lambda: (key, cert))
    monkeypatch.setenv("PATH", str(tmp_path))  # no openssl on PATH
    with pytest.raises(RuntimeError, match="self-signed"):
        runtime._resolve_tls_paths(_tls_settings())


# --- detection stack ---------------------------------------------------------


def _start_fake_stack(monkeypatch, tmp_path, *, detection, recording, **recording_settings):
    """Run start_detection_stack on fake CV modules.

    Returns (result, RecordingManager arguments, add_detector arguments).
    """
    recorder_args, cameras = {}, []

    class FakeRecordingManager:
        def __init__(self, **kwargs):
            recorder_args.update(kwargs)

        def start(self):
            pass

        def get_database_connection(self):
            return None

    class FakeDetectorManager:
        def __init__(self, **_kwargs):
            pass

        def add_detector(self, **kwargs):
            cameras.append(kwargs)

    fakes = {
        "spectrax.detection.config": types.SimpleNamespace(DetectorConfig=MagicMock()),
        "spectrax.detection.detector": types.SimpleNamespace(DetectorManager=FakeDetectorManager),
        "spectrax.recording.db": types.SimpleNamespace(RecordingsAPI=MagicMock()),
        "spectrax.recording.recorder": types.SimpleNamespace(
            RecordingManager=FakeRecordingManager
        ),
    }
    for name, mod in fakes.items():
        monkeypatch.setitem(sys.modules, name, mod)

    settings = SpectraXSettings(
        detection={"enabled": detection},
        recording={"enabled": recording, "recordings_dir": str(tmp_path), **recording_settings},
    )
    result = runtime.start_detection_stack(
        settings, rtsp_urls=["rtsp://h/a", "rtsp://h/b"], event_bus="bus"
    )
    return result, recorder_args, cameras


def test_max_storage_gb_reaches_recording_manager(tmp_path, monkeypatch):
    _, captured, _ = _start_fake_stack(
        monkeypatch, tmp_path, detection=False, recording=True, max_storage_gb=2.5
    )
    assert captured["max_storage_gb"] == 2.5
    assert captured["event_bus"] == "bus"


@pytest.mark.parametrize(
    ("detection", "recording", "records"),
    [(True, True, True), (True, False, False), (False, True, False), (False, False, False)],
)
def test_cameras_always_run_and_record_only_with_detection(
    tmp_path, monkeypatch, detection, recording, records
):
    (recorder, _, manager), _, cameras = _start_fake_stack(
        monkeypatch, tmp_path, detection=detection, recording=recording
    )
    assert manager is not None
    assert [(c["source_url"], c["enable_recording"]) for c in cameras] == [
        ("rtsp://h/a", records),
        ("rtsp://h/b", records),
    ]
    # Without detection it still cleans up old recordings and events.
    assert (recorder is not None) is recording


def _start_app_without_cv(monkeypatch, tmp_path, *, detection, recording):
    for name in ("spectrax.detection", "spectrax.detection.config"):
        monkeypatch.setitem(sys.modules, name, None)  # importing it raises ModuleNotFoundError
    settings = SpectraXSettings(
        detection={"enabled": detection},
        recording={"enabled": recording, "recordings_dir": str(tmp_path)},
    )
    lifespan = make_production_lifespan(settings, manage_mediamtx=False)
    app = create_app(settings=settings, secrets=MemorySecretsStore(), lifespan=lifespan)
    with TestClient(app) as client:
        return client.get("/login").status_code


def test_app_starts_without_the_cv_extra_when_nothing_needs_it(tmp_path, monkeypatch, caplog):
    status = _start_app_without_cv(monkeypatch, tmp_path, detection=False, recording=False)
    assert status == 200
    assert "live view needs the `cv` extra" in caplog.text


@pytest.mark.parametrize(("detection", "recording"), [(True, False), (False, True)])
def test_app_does_not_start_without_the_cv_extra_it_needs(
    tmp_path, monkeypatch, detection, recording
):
    with pytest.raises(ModuleNotFoundError):
        _start_app_without_cv(monkeypatch, tmp_path, detection=detection, recording=recording)


# --- serve error handling / async lifespan -----------------------------------


def test_serve_exits_nonzero_when_credentials_fail(monkeypatch):
    """serve must report a credentials failure and exit 1, not start the server."""
    from typer.testing import CliRunner

    import uvicorn

    from spectrax import cli, credentials

    def boom(_store):
        raise PermissionError("secrets file mode is 0o644")

    started = []
    monkeypatch.setattr(cli, "select_secrets_store", MemorySecretsStore)
    monkeypatch.setattr(credentials, "get_credentials", boom)
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: started.append(True))

    result = CliRunner().invoke(cli.app, ["serve", "--no-mediamtx", "--no-detection"])

    assert result.exit_code == 1
    assert "0o644" in result.output
    assert started == []


def test_lifespan_waits_for_mediamtx_without_blocking(monkeypatch, tmp_path):
    """The MediaMTX settle delay must be awaited, not time.sleep in the event loop."""
    import asyncio
    import time

    def blocking_sleep(_seconds):
        raise AssertionError("time.sleep called inside async lifespan")

    awaited = []

    async def fake_async_sleep(seconds):
        awaited.append(seconds)

    monkeypatch.setattr(time, "sleep", blocking_sleep)
    monkeypatch.setattr(asyncio, "sleep", fake_async_sleep)
    monkeypatch.setattr(runtime, "start_mediamtx_for_settings", lambda *_: MagicMock())
    monkeypatch.setattr("spectrax.mediamtx.process.stop", lambda _proc: None)

    settings = SpectraXSettings(
        detection={"enabled": False},
        recording={"enabled": False, "recordings_dir": str(tmp_path)},
    )
    lifespan = make_production_lifespan(settings, manage_mediamtx=True, start_detection=False)
    app = create_app(settings=settings, secrets=MemorySecretsStore(), lifespan=lifespan)

    async def run():
        async with lifespan(app):
            pass

    asyncio.run(run())
    assert awaited == [1.0]


def test_start_mediamtx_writes_callback_config_without_passwords(tmp_path, monkeypatch):
    import yaml

    from spectrax.credentials import get_credentials

    monkeypatch.setenv("SPECTRAX_STATE_DIR", str(tmp_path))
    launched = []
    monkeypatch.setattr("spectrax.mediamtx.process.launch", launched.append)
    store = MemorySecretsStore()
    settings = SpectraXSettings(
        cameras=["video/cam1"], detection={"port": 8123}, security={"use_tls": False}
    )

    runtime.start_mediamtx_for_settings(settings)

    text = launched[0].read_text(encoding="utf-8")
    creds = get_credentials(store)
    assert creds["publish_pass"] not in text and creds["read_pass"] not in text
    cfg = yaml.safe_load(text)
    assert cfg["authHTTPAddress"] == "http://127.0.0.1:8123/internal/mediamtx-auth"
    assert cfg["rtspAddress"] == "127.0.0.1:8554"
    assert cfg["paths"] == {"video/cam1": {"source": "publisher"}}


# --- Ctrl+C -------------------------------------------------------------------

_SERVE = """
import sys
from pathlib import Path
import uvicorn
from spectrax import runtime
from spectrax.app import create_app
from spectrax.config import SpectraXSettings
from spectrax.credentials import create_api_key
from spectrax.secrets import MemorySecretsStore

class Manager:
    stopping = False
    def begin_stop(self): self.stopping = True
    def get_detector(self, _id): return self
    def get_frame_jpeg(self, _id): return b"jpeg"
    def stop_all(self): print("stop_all", flush=True)

runtime.start_detection_stack = lambda *a, **k: (None, None, Manager())
settings = SpectraXSettings(recording={"recordings_dir": sys.argv[1]})
store = MemorySecretsStore()
print("key", create_api_key(store, "t"), flush=True)
app = create_app(settings=settings, secrets=store,
                 lifespan=runtime.make_production_lifespan(settings, manage_mediamtx=False))
uvicorn.run(app, host="127.0.0.1", port=0, timeout_graceful_shutdown=20)
"""


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM])
def test_signal_ends_open_streams_normally_before_the_graceful_timeout(tmp_path, sig):
    """Endless responses must end by themselves: uvicorn waits for them first."""
    log = tmp_path / "log"
    with log.open("w") as out:
        proc = subprocess.Popen(
            [sys.executable, "-u", "-c", _SERVE, str(tmp_path)], stdout=out, stderr=out
        )
    try:
        deadline = time.monotonic() + 15
        while not (match := re.search(r"127\.0\.0\.1:(\d+) ", log.read_text())):
            assert proc.poll() is None and time.monotonic() < deadline, log.read_text()
            time.sleep(0.05)
        key = re.search(r"key (\S+)", log.read_text())[1]
        responses = []
        for path in ("/api/v1/events/stream", "/api/v1/streams/cam/live.mjpeg"):
            conn = http.client.HTTPConnection("127.0.0.1", int(match[1]), timeout=10)
            conn.request("GET", path, headers={"Authorization": f"Bearer {key}"})
            responses.append(conn.getresponse())
        proc.send_signal(sig)
        for response in responses:
            assert response.status == 200
            response.read()  # raises IncompleteRead if the connection was cut
        proc.wait(timeout=10)
    finally:
        proc.kill()
        proc.wait()
    text = log.read_text()
    assert "stop_all" in text and "Application shutdown complete" in text
    assert "Traceback" not in text and "Cancel" not in text
