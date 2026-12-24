"""Configuration: MediaMTX helpers + pydantic-settings SpectraXSettings."""

from __future__ import annotations

import fcntl
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import typer
import yaml
from pydantic import BaseModel, Field, ValidationError, field_validator
from pydantic_settings import (
    BaseSettings,
    EnvSettingsSource,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

from .constants import DEFAULT_PATHS
from .paths import default_config_path, setup_overlay_path


# ---------------------------------------------------------------------------
# MediaMTX config generation
# ---------------------------------------------------------------------------


def host_port(host: str, port: int) -> str:
    """``host:port`` with IPv6 literals bracketed, as MediaMTX listeners expect."""
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def loopback_host(bind_ip: str) -> str:
    """Loopback address the core and MediaMTX use to reach each other."""
    if bind_ip in ("0.0.0.0", "127.0.0.1"):
        return "127.0.0.1"
    if bind_ip in ("::", "::1"):
        return "::1"
    raise ValueError(
        f"network.bind={bind_ip!r} is not supported with MediaMTX: the core must listen "
        "on loopback for the /internal/mediamtx-auth callback. "
        "Use 127.0.0.1 (local only) or 0.0.0.0 (all interfaces)."
    )


def create_config(
    bind_ip: str,
    paths: List[str],
    core_port: int,
    tls_key: Optional[str] = None,
    tls_cert: Optional[str] = None,
) -> Dict:
    """Create a MediaMTX config dict that delegates stream auth to the core.

    Holds no stream credentials: MediaMTX POSTs each publish/read attempt to
    ``/internal/mediamtx-auth`` on ``core_port``. Listeners bind to ``bind_ip``;
    unused protocols and the api/metrics/pprof/playback servers stay off.
    """
    callback = host_port(loopback_host(bind_ip), core_port)
    config: Dict[str, Any] = {
        "paths": {path: {"source": "publisher"} for path in paths},
        "authMethod": "http",
        "authHTTPAddress": f"http://{callback}/internal/mediamtx-auth",
        "authHTTPExclude": [],  # api/metrics/pprof go to the callback too, which denies them
        "rtsp": True,
        "rtspTransports": ["tcp"],
        "rtspAddress": host_port(bind_ip, 8554),
        "rtspsAddress": host_port(bind_ip, 8322),
        "hls": True,
        "hlsAddress": host_port(bind_ip, 8888),
        "rtmp": False,
        "webrtc": False,
        "srt": False,
        "api": False,
        "metrics": False,
        "pprof": False,
        "playback": False,
    }

    if tls_key and tls_cert:
        config["rtspEncryption"] = "strict"
        config["rtspServerKey"] = tls_key
        config["rtspServerCert"] = tls_cert

    return config


def write_cfg(
    cfg_path: Path,
    bind_ip: str,
    paths: List[str],
    core_port: int,
    tls_key: Optional[str] = None,
    tls_cert: Optional[str] = None,
) -> None:
    """Generate mediamtx.yml at cfg_path."""
    config = create_config(bind_ip, paths, core_port, tls_key, tls_cert)
    cfg_path.write_text(yaml.safe_dump(config), encoding="utf-8")
    os.chmod(cfg_path, 0o600)


def load_config_paths(config_path: Path) -> List[str]:
    """Load path names from an existing mediamtx.yml file."""
    try:
        with open(config_path, encoding="utf-8") as f:
            config = yaml.safe_load(f) or {}
        paths_config = config.get("paths", {})
        if not paths_config:
            typer.secho("No paths found in configuration", fg=typer.colors.RED)
            raise typer.Exit(1)
        return list(paths_config.keys())
    except typer.Exit:
        raise
    except Exception as e:
        typer.secho(f"Failed to load paths: {e}", fg=typer.colors.RED)
        raise typer.Exit(1) from e


# ---------------------------------------------------------------------------
# Camera names
# ---------------------------------------------------------------------------

_CAMERA_NAME = re.compile(r"[A-Za-z0-9_-]+(/[A-Za-z0-9_-]+)*")
_CAMERA_RULE = "use letters, digits, - and _ (with / between parts, e.g. video/front-door)."


def mask_camera(name: str) -> str:
    """The name, or ``***`` for a hand-written entry, which may hold credentials."""
    return name if _CAMERA_NAME.fullmatch(name) else "***"


def normalize_cameras(names: List[str]) -> List[str]:
    """Check camera names; a plain ``iphone`` becomes ``video/iphone``.

    The names become MediaMTX paths and URL parts. Recordings are labelled with
    the last part only, so that part must be unique.
    """
    if not names:
        raise ValueError("Enter at least one camera name.")
    cameras: List[str] = []
    seen: set[str] = set()
    for name in names:
        if not _CAMERA_NAME.fullmatch(name):
            raise ValueError(f"Invalid camera name {name!r}: {_CAMERA_RULE}")
        label = name.rsplit("/", 1)[-1]
        if label.lower() in seen:
            raise ValueError(f"Camera name {label!r} is used twice.")
        seen.add(label.lower())
        cameras.append(name if "/" in name else f"video/{name}")
    return cameras


# ---------------------------------------------------------------------------
# pydantic-settings model
# ---------------------------------------------------------------------------


def _empty_list_to_none(v: Any) -> Any:
    """Treat [] as None ("all") for class-filter fields."""
    if v is None:
        return None
    if isinstance(v, list) and len(v) == 0:
        return None
    return v


class NetworkConfig(BaseModel):
    bind: str = "127.0.0.1"


class DetectionResolution(BaseModel):
    width: int = 960
    height: int = 540


class DetectionStreamConfig(BaseModel):
    buffer_size: int = 10
    reconnect_interval: int = 5


class DetectionFilters(BaseModel):
    classes: Optional[List[str]] = None
    min_area: Optional[int] = None
    max_area: Optional[int] = None

    @field_validator("classes", mode="before")
    @classmethod
    def classes_empty_to_none(cls, v: Any) -> Any:
        return _empty_list_to_none(v)


class DetectionTrackingConfig(BaseModel):
    enabled: bool = True
    track_thresh: float = 0.25
    track_buffer: int = 30
    match_thresh: float = 0.8
    frame_rate: int = 30


class DetectionConfig(BaseModel):
    enabled: bool = True
    port: int = 8080
    model: str = "yolov8n.pt"
    confidence: float = Field(default=0.4, ge=0.0, le=1.0)
    resolution: DetectionResolution = Field(default_factory=DetectionResolution)
    stream: DetectionStreamConfig = Field(default_factory=DetectionStreamConfig)
    filters: DetectionFilters = Field(default_factory=DetectionFilters)
    tracking: DetectionTrackingConfig = Field(default_factory=DetectionTrackingConfig)


class AppearanceBox(BaseModel):
    thickness: int = 2
    color: str = "green"


class AppearanceLabel(BaseModel):
    text_scale: float = 0.5
    text_thickness: int = 1
    text_padding: int = 10
    position: str = "top_left"
    border_radius: int = 0


class AppearanceConfig(BaseModel):
    box: AppearanceBox = Field(default_factory=AppearanceBox)
    label: AppearanceLabel = Field(default_factory=AppearanceLabel)


class RecordingConfig(BaseModel):
    enabled: bool = True
    min_confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    pre_buffer_seconds: int = 10
    post_buffer_seconds: int = 10
    max_storage_gb: float = 10.0
    recordings_dir: str = "~/video-feed-recordings"
    record_objects: Optional[List[str]] = None
    codec: str = "avc1"

    @field_validator("record_objects", mode="before")
    @classmethod
    def record_objects_empty_to_none(cls, v: Any) -> Any:
        return _empty_list_to_none(v)

    def expanded_recordings_dir(self) -> str:
        return os.path.expanduser(self.recordings_dir)


class EventsConfig(BaseModel):
    retention_days: int = Field(default=30, ge=1)  # events older than this are pruned


class SecurityConfig(BaseModel):
    use_tls: bool = True
    tls_key: str = ""
    tls_cert: str = ""


class MediamtxConfig(BaseModel):
    """Process ownership for MediaMTX."""

    managed: bool = True  # True: lifespan/CLI spawns child; False: external unit


class SpectraXSettings(BaseSettings):
    """Validated application settings (YAML + SPECTRAX_* env overrides)."""

    model_config = SettingsConfigDict(
        env_prefix="SPECTRAX_",
        env_nested_delimiter="__",
        extra="ignore",
        hide_input_in_errors=True,  # a hand-written value may hold a password
    )

    cameras: List[str] = Field(default_factory=lambda: list(DEFAULT_PATHS))
    network: NetworkConfig = Field(default_factory=NetworkConfig)
    detection: DetectionConfig = Field(default_factory=DetectionConfig)
    appearance: AppearanceConfig = Field(default_factory=AppearanceConfig)
    recording: RecordingConfig = Field(default_factory=RecordingConfig)
    events: EventsConfig = Field(default_factory=EventsConfig)
    security: SecurityConfig = Field(default_factory=SecurityConfig)
    mediamtx: MediamtxConfig = Field(default_factory=MediamtxConfig)

    @field_validator("cameras")
    @classmethod
    def cameras_are_plain_names(cls, v: List[str]) -> List[str]:
        # The error names the position only, because the entry may hold a password.
        for number, name in enumerate(v, start=1):
            if not _CAMERA_NAME.fullmatch(name):
                raise ValueError(f"camera {number} in the list is not a valid name: {_CAMERA_RULE}")
        return v

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        # First source wins: env overrides YAML/init kwargs.
        return env_settings, init_settings, dotenv_settings, file_secret_settings


def _read_yaml(path: Path) -> Dict[str, Any]:
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"Config file not found: {path}")
    with open(path, encoding="utf-8") as f:
        loaded = yaml.safe_load(f) or {}
    if not isinstance(loaded, dict):
        raise ValueError(f"Config root must be a mapping: {path}")
    return loaded


def _deep_merge(base: Dict[str, Any], over: Dict[str, Any]) -> Dict[str, Any]:
    """Return base updated with over; nested mappings merge, other values replace."""
    merged = dict(base)
    for key, value in over.items():
        old = merged.get(key)
        both_maps = isinstance(old, dict) and isinstance(value, dict)
        merged[key] = _deep_merge(old, value) if both_maps else value
    return merged


def load_settings(path: Path | None = None) -> SpectraXSettings:
    """Load settings from YAML (optional) with env overrides.

    Args:
        path: Config file path. ``None`` uses defaults only (+ env).
              Explicit missing path raises ``FileNotFoundError``.
    """
    return SpectraXSettings(**(_read_yaml(path) if path is not None else {}))


def config_files(path: Path | None = None) -> List[Path]:
    """Config files in effect, later ones winning (env vars still win over all).

    An explicit path stands alone. Otherwise: the default config, then the
    overlay saved by ``spectrax setup`` and the settings API; each only if present.
    """
    if path is not None:
        return [Path(path)]
    return [p for p in (default_config_path(), setup_overlay_path()) if p.is_file()]


def load_settings_or_default(
    path: Path | None = None, changes: Optional[Dict[str, Any]] = None
) -> SpectraXSettings:
    """Load and merge ``config_files(path)``, then ``changes``, with env overrides."""
    data: Dict[str, Any] = {}
    for file in config_files(path):
        data = _deep_merge(data, _read_yaml(file))
    return SpectraXSettings(**_deep_merge(data, changes or {}))


def env_overrides() -> Dict[str, Any]:
    """Settings given by ``SPECTRAX_*`` env vars, nested like the config file."""
    return EnvSettingsSource(SpectraXSettings)()


def _replace_file(path: Path, text: str) -> None:
    """Write a private (0600) file atomically; on failure the old one stays."""
    # mkstemp creates a new 0600 file, so a planted symlink is never followed.
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f"{path.stem}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def update_setup_overlay(
    changes: Dict[str, Any],
    check: Optional[Callable[[Optional[SpectraXSettings], SpectraXSettings], None]] = None,
) -> Path:
    """Merge changes into the saved overlay. The commented default config stays as is.

    Raises ``ValueError`` and writes nothing if the next start would reject the result.
    ``check(before, after)`` runs under the lock and can raise to refuse the change;
    ``before`` is None when the settings saved so far are invalid.
    """
    path = setup_overlay_path()
    # Lock a separate file, because replacing the overlay swaps its inode. flock covers
    # threads (each call opens its own handle) and `spectrax setup` in another process.
    # O_NOFOLLOW and no O_TRUNC: a planted symlink is refused, not emptied.
    lock = os.open(path.with_suffix(".lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        default = default_config_path()
        base = _read_yaml(default) if default.is_file() else {}
        old = _read_yaml(path) if path.is_file() else {}
        new = _deep_merge(old, changes)
        after = SpectraXSettings(**_deep_merge(base, new))
        if check is not None:
            try:
                before = SpectraXSettings(**_deep_merge(base, old))
            except ValidationError:
                before = None  # this change repairs it
            check(before, after)
        _replace_file(
            path,
            "# Written by `spectrax setup` and the settings API; comments are not kept.\n"
            "# Overrides config/spectrax.yml unless --config is given.\n" + yaml.safe_dump(new),
        )
    finally:
        os.close(lock)  # also releases the lock
    return path


def write_setup_overlay(cameras: List[str], bind: str) -> Path:
    """Save the ``spectrax setup`` answers, keeping other saved settings."""
    return update_setup_overlay({"cameras": cameras, "network": {"bind": bind}})
