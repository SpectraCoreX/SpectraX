"""``/api/v1`` — the versioned module contract (PLAN.md §3.1).

Most endpoints re-register the legacy handlers under v1 paths with an explicit
``response_model``; the few wrappers below only adapt paths or add a 404 for
unknown ids. No business logic lives here. Every route requires read scope
(router dependency) except ``POST /auth/login``; DELETE and settings need admin.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.openapi.utils import get_openapi
from fastapi.responses import Response, StreamingResponse
from fastapi.routing import APIRoute

from spectrax import __version__
from spectrax.api import models
from spectrax.api.deps import (
    get_detector_manager,
    get_event_bus,
    get_recordings_api,
    get_recordings_dir,
    get_settings,
)
from spectrax.api.errors import V1_PREFIX, ErrorResponse
from spectrax.auth_gate import AuthPrincipal, require_read
from spectrax.config import mask_camera
from spectrax.events import EventType, sse_stream
from spectrax.routes import auth, files, recordings, settings, statistics, video

_ERRORS: dict[int | str, dict[str, Any]] = {
    code: {"model": ErrorResponse} for code in (401, 403, 404, 422, 500, 503)
}

public_router = APIRouter(prefix=V1_PREFIX, responses=_ERRORS)
router = APIRouter(prefix=V1_PREFIX, responses=_ERRORS, dependencies=[Depends(require_read)])

# --- auth -----------------------------------------------------------------

public_router.add_api_route(
    "/auth/login", auth.login, methods=["POST"],
    response_model=auth.LoginResponse, tags=["auth"],
)
router.add_api_route(
    "/auth/logout", auth.logout, methods=["POST"],
    response_model=models.LogoutResponse, tags=["auth"],
)

# --- streams --------------------------------------------------------------


def _known_stream(stream_id: str, manager: Any = Depends(get_detector_manager)) -> Any:
    if manager.get_detector(stream_id) is None:
        raise HTTPException(status_code=404, detail=f"Stream {stream_id} not found")
    return manager


@router.get("/streams", response_model=models.StreamList, tags=["streams"])
async def list_streams(request: Request, manager: Any = Depends(get_detector_manager)):
    streams = statistics.stream_statuses(manager, request.app.state.recordings_api)
    return {
        "streams": [{"id": sid, **s} for sid, s in streams.items()],
        "default_stream": manager.default_detector_id,
    }


@router.get("/streams/{stream_id}", response_model=models.Stream, tags=["streams"])
async def get_stream(
    stream_id: str, request: Request, manager: Any = Depends(get_detector_manager)
):
    streams = statistics.stream_statuses(manager, request.app.state.recordings_api)
    if stream_id not in streams:
        raise HTTPException(status_code=404, detail=f"Stream {stream_id} not found")
    return {"id": stream_id, **streams[stream_id]}


@router.get(
    "/streams/{stream_id}/live.mjpeg",
    response_class=StreamingResponse,
    responses={200: {"content": {"multipart/x-mixed-replace": {}}}},
    tags=["streams"],
)
async def stream_live(
    stream_id: str,
    manager: Any = Depends(_known_stream),
    principal: AuthPrincipal = Depends(require_read),
):
    return await video.video_feed(stream_id, manager, principal)


@router.get(
    "/streams/{stream_id}/snapshot.jpg",
    response_class=Response,
    responses={200: {"content": {"image/jpeg": {}}}},
    tags=["streams"],
)
async def stream_snapshot(
    stream_id: str,
    manager: Any = Depends(_known_stream),
    principal: AuthPrincipal = Depends(require_read),
):
    return await video.video_frame(stream_id, manager, principal)


# --- recordings -----------------------------------------------------------

router.add_api_route(
    "/recordings", recordings.get_recordings,
    response_model=models.RecordingList, tags=["recordings"],
)
router.add_api_route(
    "/recordings/{recording_id}", recordings.get_recording_detail,
    response_model=models.Recording, tags=["recordings"],
)
router.add_api_route(
    "/recordings/{recording_id}", recordings.delete_recording, methods=["DELETE"],
    response_model=models.DeleteResult, tags=["recordings"],
)


async def _recording_file(
    recording_id: int, column: str, api: Any, rec_dir: Path, principal: AuthPrincipal
) -> Response:
    recording = api.get_recording_by_id(recording_id)
    if not recording or not recording.get(column):
        raise HTTPException(status_code=404, detail=f"Recording {recording_id} file not found")
    absolute = os.path.abspath(os.path.expanduser(recording[column]))
    relative = os.path.relpath(absolute, os.path.abspath(rec_dir))
    # files.serve_recording_file enforces the traversal and extension checks.
    return await files.serve_recording_file(relative, rec_dir, principal)


@router.get(
    "/recordings/{recording_id}/video",
    response_class=Response,
    responses={200: {"content": {"video/mp4": {}}}},
    tags=["recordings"],
)
async def recording_video(
    recording_id: int,
    api: Any = Depends(get_recordings_api),
    rec_dir: Path = Depends(get_recordings_dir),
    principal: AuthPrincipal = Depends(require_read),
):
    return await _recording_file(recording_id, "file_path", api, rec_dir, principal)


@router.get(
    "/recordings/{recording_id}/thumbnail",
    response_class=Response,
    responses={200: {"content": {"image/jpeg": {}}}},
    tags=["recordings"],
)
async def recording_thumbnail(
    recording_id: int,
    api: Any = Depends(get_recordings_api),
    rec_dir: Path = Depends(get_recordings_dir),
    principal: AuthPrincipal = Depends(require_read),
):
    return await _recording_file(recording_id, "thumbnail_path", api, rec_dir, principal)


# --- stats ----------------------------------------------------------------

router.add_api_route(
    "/stats/objects", statistics.get_object_stats,
    response_model=models.ObjectStatsResponse, tags=["stats"],
)
router.add_api_route(
    "/stats/time", statistics.get_time_stats,
    response_model=models.TimeStatsResponse, tags=["stats"],
)
router.add_api_route(
    "/stats/summary", recordings.get_recording_stats,
    response_model=models.RecordingSummary, tags=["stats"],
)


@router.get(
    "/stats/streams/{stream_id}", response_model=models.StreamRecordingStats, tags=["stats"]
)
async def stream_stats(stream_id: str, api: Any = Depends(get_recordings_api)):
    return api.get_stream_stats(stream_id)


# --- events ---------------------------------------------------------------


@router.get("/events", response_model=models.EventList, tags=["events"])
def list_events(
    type: Optional[EventType] = None,
    stream_id: Optional[str] = None,
    after_id: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=1000),
    bus: Any = Depends(get_event_bus),
):
    """Event history, oldest first. Page with ``after_id`` = last id seen."""
    events = bus.query(after_id=after_id, type=type, stream_id=stream_id, limit=limit)
    return {"events": events}


@router.get(
    "/events/stream",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}},
    tags=["events"],
)
async def stream_events(
    request: Request,
    last_event_id_header: Optional[int] = Header(None, alias="Last-Event-ID", ge=0),
    last_event_id: Optional[int] = Query(None, ge=0),
    bus: Any = Depends(get_event_bus),
):
    """SSE: replays ids > ``Last-Event-ID`` (header, or query fallback), then streams live."""
    queue = bus.subscribe()  # before replay, so nothing published meanwhile is missed
    after = last_event_id_header if last_event_id_header is not None else last_event_id
    return StreamingResponse(
        sse_stream(bus, queue, after, request.is_disconnected),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# --- system ---------------------------------------------------------------


@router.get("/system/health", response_model=models.Health, tags=["system"])
async def system_health(request: Request):
    manager = request.app.state.detector_manager
    detectors = manager is not None
    recordings_ready = request.app.state.recordings_api is not None
    online = [s["online"] for s in manager.get_detector_status().values()] if detectors else []
    healthy = recordings_ready and bool(online) and all(online)
    return {
        "status": "ok" if healthy else "degraded",
        "detectors": detectors,
        "recordings": recordings_ready,
        "streams_online": sum(online),
        "streams_total": len(online),
    }


@router.get("/system/status", response_model=models.SystemStatus, tags=["system"])
async def system_status(manager: Any = Depends(get_detector_manager)):
    return {
        "version": __version__,
        "default_stream": manager.default_detector_id,
        "streams": manager.get_detector_status(),
    }


@router.get("/system/config", response_model=models.RedactedConfig, tags=["system"])
async def system_config(config: Any = Depends(get_settings)):
    return config.model_copy(update={"cameras": [mask_camera(c) for c in config.cameras]})


router.add_api_route(
    "/system/settings", settings.read_settings,
    response_model=models.SettingsState, tags=["system"],
)
router.add_api_route(
    "/system/settings", settings.change_settings, methods=["PATCH"],
    response_model=models.SettingsState, responses={409: {"model": ErrorResponse}},
    tags=["system"],
)


# --- contract -------------------------------------------------------------


def v1_openapi(app: FastAPI) -> dict[str, Any]:
    """OpenAPI document restricted to ``/api/v1`` routes (the frozen contract)."""
    routes = [
        r for r in app.routes if isinstance(r, APIRoute) and r.path.startswith(V1_PREFIX)
    ]
    return get_openapi(title="SpectraX API", version="1.0.0", routes=routes)
