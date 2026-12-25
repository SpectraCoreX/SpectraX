"""Production runtime: MediaMTX + detection + recording owned by FastAPI lifespan.

Heavy CV imports are lazy so ``create_app`` stays importable without torch.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import subprocess
import threading
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Iterator, List, Optional
from urllib.parse import quote

from fastapi import FastAPI

from spectrax import notifier
from spectrax.config import SpectraXSettings, host_port, loopback_host, write_cfg
from spectrax.credentials import get_credentials
from spectrax.events import EventBus
from spectrax.paths import default_tls_paths, state_dir
from spectrax.secrets import SecretsStore

logger = logging.getLogger("spectrax.runtime")


def build_viewer_rtsp_urls(settings: SpectraXSettings, creds: dict) -> List[str]:
    """Build loopback RTSP(S) viewer URLs for each configured camera path."""
    host = loopback_host(settings.network.bind)
    use_tls = settings.security.use_tls
    user = creds["read_user"]
    password = quote(creds["read_pass"], safe="")  # user-chosen: may contain @ / % #
    urls: List[str] = []
    for path in settings.cameras:
        if use_tls:
            urls.append(f"rtsps://{user}:{password}@{host_port(host, 8322)}/{path}")
        else:
            urls.append(f"rtsp://{user}:{password}@{host_port(host, 8554)}/{path}")
    return urls


def configure_loopback_capture() -> None:
    """Let OpenCV's FFmpeg accept MediaMTX's self-signed cert.

    Safe only because ``build_viewer_rtsp_urls`` always targets loopback. OpenCV
    reads this process-wide variable on every open; an operator's value wins.
    """
    os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp|tls_verify;0")


def _resolve_tls_paths(settings: SpectraXSettings) -> tuple[Optional[str], Optional[str]]:
    sec = settings.security
    if not sec.use_tls:
        return None, None
    if sec.tls_key and sec.tls_cert:
        missing = [p for p in (sec.tls_key, sec.tls_cert) if not Path(p).is_file()]
        if missing:
            raise RuntimeError(
                f"security.use_tls is on but TLS file(s) not found: {', '.join(missing)}. "
                "Fix security.tls_key/tls_cert or unset them to auto-generate a cert."
            )
        return sec.tls_key, sec.tls_cert
    key, cert = default_tls_paths()
    if not (key.is_file() and cert.is_file()):
        _generate_self_signed_cert(key, cert)
    return str(key), str(cert)


def _generate_self_signed_cert(key: Path, cert: Path) -> None:
    """Create a self-signed RSA cert for MediaMTX RTSPS; key is chmod 0600."""
    logger.info("Generating self-signed TLS cert at %s", cert)
    cmd = [
        "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-sha256",
        "-days", "3650", "-subj", "/CN=spectrax.local",
        "-keyout", str(key), "-out", str(cert),
    ]
    try:
        subprocess.run(cmd, check=True, capture_output=True, text=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        detail = getattr(exc, "stderr", None) or exc
        raise RuntimeError(
            f"Could not generate self-signed TLS cert with openssl ({detail}). "
            "Install openssl, set security.tls_key/tls_cert, or set security.use_tls: false."
        ) from exc
    os.chmod(key, 0o600)


def start_mediamtx_for_settings(settings: SpectraXSettings) -> Any:
    """Write mediamtx.yml (no secrets) under state_dir and launch the process."""
    from spectrax.mediamtx import process as mtx

    tls_key, tls_cert = _resolve_tls_paths(settings)
    cfg_path = state_dir() / "mediamtx.yml"
    write_cfg(
        cfg_path,
        settings.network.bind,
        list(settings.cameras),
        settings.detection.port,
        tls_key=tls_key,
        tls_cert=tls_cert,
    )
    return mtx.launch(cfg_path)


def start_detection_stack(
    settings: SpectraXSettings,
    *,
    store: Optional[SecretsStore] = None,
    rtsp_urls: Optional[List[str]] = None,
    event_bus: Optional[EventBus] = None,
) -> tuple[Any, Any, Any]:
    """Start recording manager (optional), RecordingsAPI, DetectorManager.

    ``store`` supplies stream credentials when ``rtsp_urls`` is not given.
    ``event_bus`` receives detection/recording/stream events from their threads.
    Returns (recording_manager, recordings_api, detector_manager).
    """
    # Lazy: pulls opencv/torch
    from spectrax.detection.config import DetectorConfig
    from spectrax.detection.detector import DetectorManager
    from spectrax.recording.db import RecordingsAPI
    from spectrax.recording.recorder import RecordingManager

    recordings_dir = settings.recording.expanded_recordings_dir()
    os.makedirs(recordings_dir, exist_ok=True)

    recording_manager = None
    recordings_api = None
    if settings.recording.enabled:
        record_objects = settings.recording.record_objects
        recording_manager = RecordingManager(
            recordings_dir=recordings_dir,
            min_confidence=settings.recording.min_confidence,
            pre_detection_buffer=settings.recording.pre_buffer_seconds,
            post_detection_buffer=settings.recording.post_buffer_seconds,
            record_objects=list(record_objects) if record_objects else [],
            codec=settings.recording.codec,
            max_storage_gb=settings.recording.max_storage_gb,
            event_bus=event_bus,
        )
        recording_manager.start()
        recordings_api = RecordingsAPI(
            db_connection=recording_manager.get_database_connection()
        )

    # Without detection the cameras still run, for the live view only.
    detector_manager = DetectorManager(recording_manager=recording_manager, event_bus=event_bus)
    detector_config = DetectorConfig.from_settings(settings)

    if rtsp_urls is None:
        if store is None:
            raise ValueError("start_detection_stack needs store or rtsp_urls")
        rtsp_urls = build_viewer_rtsp_urls(settings, get_credentials(store))
        configure_loopback_capture()
    for url in rtsp_urls:
        detector_manager.add_detector(
            source_url=url,
            config=detector_config,
            enable_recording=settings.detection.enabled and settings.recording.enabled,
        )

    # With recording off, still expose API for existing files
    if recordings_api is None and Path(recordings_dir).exists():
        db_path = Path(recordings_dir) / "recordings.db"
        if db_path.is_file():
            recordings_api = RecordingsAPI(db_path=str(db_path))

    return recording_manager, recordings_api, detector_manager


@contextmanager
def _on_exit_signal(callback: Callable[[], None]) -> Iterator[None]:
    """Run ``callback`` on the event loop when SIGINT/SIGTERM arrives.

    uvicorn waits for open connections before it runs the lifespan shutdown, so
    endless responses (SSE, MJPEG) must be told to end earlier than that. uvicorn
    installs its handlers before the lifespan starts; they still run after ours.
    """
    if threading.current_thread() is not threading.main_thread():
        yield  # signals can only be handled in the main thread (e.g. not in TestClient)
        return
    loop = asyncio.get_running_loop()
    previous = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}

    def handler(sig: int, frame: Any) -> None:
        loop.call_soon_threadsafe(callback)
        previous[sig](sig, frame)

    wrapped = [sig for sig, handle in previous.items() if callable(handle)]
    for sig in wrapped:
        signal.signal(sig, handler)
    try:
        yield
    finally:
        for sig in wrapped:
            signal.signal(sig, previous[sig])


def make_production_lifespan(
    settings: SpectraXSettings,
    *,
    manage_mediamtx: bool = True,
    start_detection: bool = True,
) -> Callable[[FastAPI], AsyncIterator[None]]:
    """Return a FastAPI lifespan that owns MediaMTX + detection + DB."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        mediamtx_proc = None
        notifier_proc = None
        recording_manager = None
        recordings_api = None
        detector_manager = None
        event_bus = None

        def begin_shutdown() -> None:
            if event_bus is not None:
                event_bus.end_streams()
            if detector_manager is not None:
                detector_manager.begin_stop()

        app.state.settings = settings
        app.state.recordings_dir = settings.recording.expanded_recordings_dir()

        try:
            # Events share the recordings DB (RecordingManager's default db_path).
            os.makedirs(app.state.recordings_dir, exist_ok=True)
            event_bus = EventBus(
                str(Path(app.state.recordings_dir) / "recordings.db"),
                retention_days=settings.events.retention_days,
            )
            event_bus.prune()  # the recorder's hourly cleanup loop prunes after this
            app.state.event_bus = event_bus

            if manage_mediamtx and settings.mediamtx.managed:
                logger.info("Starting managed MediaMTX...")
                mediamtx_proc = start_mediamtx_for_settings(settings)
                app.state.mediamtx_process = mediamtx_proc
                await asyncio.sleep(1.0)  # let MediaMTX open its listeners

            # MediaMTX authenticates every connection via /internal/mediamtx-auth,
            # but uvicorn only accepts requests after this lifespan startup returns.
            # A detector's first RTSP attempt can therefore be denied; its capture
            # loop retries every detection.stream.reconnect_interval seconds, so it
            # connects once the server is up. Cameras publishing early retry likewise.

            if start_detection:
                logger.info("Starting cameras...")
                try:
                    recording_manager, recordings_api, detector_manager = start_detection_stack(
                        settings, store=app.state.secrets, event_bus=event_bus
                    )
                except ModuleNotFoundError as e:
                    if settings.detection.enabled or settings.recording.enabled:
                        raise
                    logger.warning("No cameras: the live view needs the `cv` extra (%s)", e)
                app.state.recordings_api = recordings_api
                app.state.detector_manager = detector_manager
                app.state.recording_manager = recording_manager

            try:
                notifier_proc = notifier.launch(settings)
            except (OSError, ValueError) as e:  # alerts are optional, recording is not
                logger.error("Could not start the Telegram notifier: %s", e)

            with _on_exit_signal(begin_shutdown):
                yield
        finally:
            logger.info("Shutting down runtime...")
            if notifier_proc is not None:
                notifier.stop(notifier_proc)
            if detector_manager is not None:
                try:
                    detector_manager.stop_all()
                except Exception:
                    logger.exception("Error stopping detectors")
            if recording_manager is not None:
                stop = getattr(recording_manager, "stop", None)
                if callable(stop):
                    try:
                        stop()
                    except Exception:
                        logger.exception("Error stopping recording manager")
            if recordings_api is not None:
                try:
                    recordings_api.close()
                except Exception:
                    logger.exception("Error closing recordings API")
            if mediamtx_proc is not None:
                from spectrax.mediamtx import process as mtx

                mtx.stop(mediamtx_proc)
            if event_bus is not None:
                event_bus.close()  # after detectors/recorder: they publish while stopping
            app.state.detector_manager = None
            app.state.event_bus = None
            app.state.recordings_api = None
            app.state.mediamtx_process = None

    return lifespan
