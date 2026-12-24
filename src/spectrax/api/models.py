"""Pydantic response models for the ``/api/v1`` contract.

Fields not listed here (server file paths, legacy ``file_url``) are dropped
from v1 responses by FastAPI's ``response_model`` filtering. Additive changes
are free; renames or removals need ``/api/v2``.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal, Optional

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

from spectrax.config import (
    AppearanceConfig,
    DetectionConfig,
    DetectionResolution,
    EventsConfig,
    MediamtxConfig,
    NetworkConfig,
    RecordingConfig,
    normalize_cameras,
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
    stream_name: str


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


# --- editable settings ----------------------------------------------------

# A fixed list, because loading an untrusted .pt file can run code.
DetectionModel = Literal["yolov8n.pt", "yolov8s.pt", "yolov8m.pt", "yolov8l.pt", "yolov8x.pt"]


class EditableDetection(BaseModel):
    enabled: bool
    confidence: float
    resolution: DetectionResolution
    model: str  # a hand-edited config can name a model outside DetectionModel


class EditableRecording(BaseModel):
    enabled: bool
    min_confidence: float
    pre_buffer_seconds: int
    post_buffer_seconds: int
    max_storage_gb: float
    record_objects: Optional[list[str]]  # null = all


class EditableSettings(BaseModel):
    cameras: list[str]  # "***" stands for an entry that is not a plain camera name
    detection: EditableDetection
    recording: EditableRecording


class SettingsState(BaseModel):
    """Saved settings, which apply on the next start."""

    settings: EditableSettings
    locked: dict[str, Literal["env", "config_file"]]  # "detection.confidence" -> what sets it
    restart_required: bool  # the saved settings differ from the running ones
    detection_models: list[str]
    detection_models_on_disk: list[str]  # any other one is downloaded at the next start


def _drop_defaults(schema: dict[str, Any]) -> None:
    for field in schema.get("properties", {}).values():
        field.pop("default", None)


class _Patch(BaseModel):
    """Only the fields sent are changed.

    ``None`` defaults mean "not sent": they are never validated, dumped
    (``exclude_unset``) or shown in the schema, and an explicit null is rejected.
    """

    model_config = ConfigDict(
        extra="forbid", strict=True, allow_inf_nan=False, json_schema_extra=_drop_defaults
    )


class ResolutionPatch(_Patch):
    width: int = Field(None, ge=160, le=3840)
    height: int = Field(None, ge=120, le=2160)


class DetectionPatch(_Patch):
    enabled: bool = None
    confidence: float = Field(None, ge=0, le=1)
    resolution: ResolutionPatch = None
    model: DetectionModel = None


ObjectClass = Annotated[str, StringConstraints(max_length=64, pattern=r"^\w[\w -]*$")]


class RecordingPatch(_Patch):
    enabled: bool = None
    min_confidence: float = Field(None, ge=0, le=1)
    pre_buffer_seconds: int = Field(None, ge=0, le=60)  # raw frames held in memory per camera
    post_buffer_seconds: int = Field(None, ge=1, le=300)
    max_storage_gb: float = Field(None, ge=1, le=100_000)
    record_objects: Optional[list[ObjectClass]] = Field(None, max_length=100)  # null or [] = all


CameraName = Annotated[str, StringConstraints(max_length=128)]


class SettingsPatch(_Patch):
    cameras: Annotated[list[CameraName], AfterValidator(normalize_cameras)] = Field(
        None, max_length=64
    )
    detection: DetectionPatch = None
    recording: RecordingPatch = None
