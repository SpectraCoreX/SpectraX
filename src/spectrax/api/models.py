"""Pydantic response models for the ``/api/v1`` contract.

Fields not listed here (server file paths, legacy ``file_url``) are dropped
from v1 responses by FastAPI's ``response_model`` filtering. Additive changes
are free; renames or removals need ``/api/v2``.
"""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel

from spectrax.config import (
    AppearanceConfig,
    DetectionConfig,
    EventsConfig,
    MediamtxConfig,
    NetworkConfig,
    RecordingConfig,
)
from spectrax.events import EventType


class LogoutResponse(BaseModel):
    authenticated: bool


# --- streams --------------------------------------------------------------


class StreamRecordingStats(BaseModel):
    recording_count: int
    total_duration: float
    latest_recording: Optional[str]


class StreamStatus(BaseModel):
    name: str
    running: bool
    online: bool  # frames are arriving from the camera
    fps: float
    source: str  # credentials masked by the detector
    model: str
    resolution: list[int]
    detections: int
    buffer_usage: float
    tracking_enabled: bool


class Stream(StreamStatus):
    id: str
    recording_stats: Optional[StreamRecordingStats]


class StreamList(BaseModel):
    streams: list[Stream]
    default_stream: Optional[str]


# --- recordings -----------------------------------------------------------


class Recording(BaseModel):
    id: int
    timestamp: str
    stream_id: Optional[str] = None
    stream_name: str
    duration: float
    confidence: float
    objects_detected: list[dict[str, Any]]  # detector-defined: class, confidence, tracker_id, ...


class RecordingList(BaseModel):
    total: int
    offset: int
    limit: int
    recordings: list[Recording]


class DeleteResult(BaseModel):
    success: bool
    message: str


# --- stats ----------------------------------------------------------------


class ObjectStats(BaseModel):
    total_recordings: int
    object_counts: dict[str, int]
    object_percentages: dict[str, float]


class ObjectStatsResponse(BaseModel):
    stats: ObjectStats


class HourCount(BaseModel):
    hour: int
    detections: int


class DayCount(BaseModel):
    day: str
    detections: int


class TimeStats(BaseModel):
    hours: list[HourCount]
    days: list[DayCount]


class TimeStatsResponse(BaseModel):
    stats: TimeStats


class TrackerAppearance(BaseModel):
    tracker_id: int
    appearances: int


class TrackerSummary(BaseModel):
    total_unique_ids: int
    most_frequent: list[TrackerAppearance]


class CameraSummary(BaseModel):
    count: int
    duration_seconds: float


class RecordingSummary(BaseModel):
    total_recordings: int
    total_duration_seconds: float
    total_size_bytes: int
    total_size_gb: float
    oldest_recording: Optional[str]
    newest_recording: Optional[str]
    objects: dict[str, int]
    trackers: TrackerSummary
    by_camera: dict[str, CameraSummary]


# --- events ---------------------------------------------------------------


class Event(BaseModel):
    """Event envelope, identical in ``GET /events`` and each SSE ``data:`` line."""

    v: int
    id: str  # monotonic; pass as Last-Event-ID / after_id
    type: EventType
    ts: str  # ISO-8601 UTC
    stream_id: Optional[str]
    data: dict[str, Any]


class EventList(BaseModel):
    events: list[Event]


# --- system ---------------------------------------------------------------


class Health(BaseModel):
    status: Literal["ok", "degraded"]
    detectors: bool
    recordings: bool
    streams_online: int
    streams_total: int


class SystemStatus(BaseModel):
    version: str
    default_stream: Optional[str]
    streams: dict[str, StreamStatus]


class RedactedConfig(BaseModel):
    """Settings minus ``security`` (TLS key/cert paths)."""

    cameras: list[str]
    network: NetworkConfig
    detection: DetectionConfig
    appearance: AppearanceConfig
    recording: RecordingConfig
    events: EventsConfig
    mediamtx: MediamtxConfig
