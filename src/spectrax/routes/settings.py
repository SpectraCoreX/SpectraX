"""Browser-editable settings, registered under ``/api/v1/system/settings`` by ``v1.py``.

Changes go to the ``setup.yml`` overlay and apply on the next start; the running
settings in ``app.state.settings`` never change.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Optional, get_args

import yaml
from fastapi import Depends, HTTPException

from spectrax.api.deps import get_config_file, get_settings
from spectrax.api.models import DetectionModel, EditableSettings, SettingsPatch
from spectrax.auth_gate import AuthPrincipal, require_admin
from spectrax.config import (
    SpectraXSettings,
    env_overrides,
    load_settings_or_default,
    mask_camera,
    update_setup_overlay,
)
from spectrax.utils import resolve_model_path

logger = logging.getLogger("spectrax.settings")

GIB = 1024**3
MAX_BUFFER_BYTES = 4 * GIB
# ponytail: assumed, because the real rate is unknown here. A faster camera uses more memory
# than estimated; use measured FPS if that matters.
ASSUMED_FPS = 30


def _leaves(data: dict[str, Any], prefix: str = "") -> list[str]:
    """Dotted names of the values in nested mappings, e.g. ``detection.confidence``."""
    names: list[str] = []
    for key, value in data.items():
        name = f"{prefix}{key}"
        names += _leaves(value, f"{name}.") if isinstance(value, dict) else [name]
    return names


def _editable(settings: SpectraXSettings) -> EditableSettings:
    return EditableSettings.model_validate(settings, from_attributes=True)


def _buffer_bytes(settings: SpectraXSettings) -> int:
    """Estimated memory for the raw pre-buffer frames of all cameras."""
    recording = settings.recording
    if not (settings.detection.enabled and recording.enabled):
        return 0  # no frames are buffered
    size = settings.detection.resolution
    frame = size.width * size.height * 3
    return frame * ASSUMED_FPS * recording.pre_buffer_seconds * len(settings.cameras)


def _check_memory(before: Optional[SpectraXSettings], after: SpectraXSettings) -> None:
    """Refuse a change that raises the estimate above the limit.

    A hand-written config may already be over it, and must stay editable.
    """
    needed = _buffer_bytes(after)
    current = _buffer_bytes(before) if before is not None else 0
    if needed > MAX_BUFFER_BYTES and needed > current:
        raise HTTPException(
            status_code=422,
            detail=f"These settings could need about {needed / GIB:.1f} GiB of memory for the "
            f"recording pre-buffer; the limit is {MAX_BUFFER_BYTES // GIB} GiB. Lower the "
            "resolution, the pre-buffer seconds or the number of cameras. Nothing was saved.",
        )


def _locked(editable: EditableSettings, config_file: Optional[Path]) -> dict[str, str]:
    """Editable fields that a saved change could not affect, and why."""
    from_env = set(_leaves(env_overrides()))
    locked = {}
    for name in _leaves(editable.model_dump()):
        if name in from_env:
            locked[name] = "env"
        elif config_file is not None:
            locked[name] = "config_file"
    return locked


def _state(running: SpectraXSettings, config_file: Optional[Path]) -> dict[str, Any]:
    saved = _editable(load_settings_or_default(config_file))
    cameras = [mask_camera(camera) for camera in saved.cameras]
    models = get_args(DetectionModel)
    return {
        "settings": saved.model_copy(update={"cameras": cameras}),
        "locked": _locked(saved, config_file),
        "restart_required": saved != _editable(running),
        "detection_models": models,
        # Resolved like the detector does: working directory first, then models/.
        "detection_models_on_disk": [m for m in models if Path(resolve_model_path(m)).is_file()],
    }


def _storage_error(exc: Exception) -> HTTPException:
    # The exception text can hold paths and file contents, so log only its type.
    logger.error("Cannot read or save settings: %s", type(exc).__name__)
    return HTTPException(
        status_code=500,
        detail="Saved settings could not be read or written. "
        "Run 'spectrax doctor' on the server for details.",
    )


def _reject_locked(changes: list[str], config_file: Optional[Path]) -> None:
    if config_file is not None:
        raise HTTPException(
            status_code=409,
            detail="The server was started with --config, so settings can only be changed "
            f"in that file. Not saved: {', '.join(changes) or 'no changes'}",
        )
    from_env = set(_leaves(env_overrides()))
    blocked = [name for name in changes if name in from_env]
    if blocked:
        raise HTTPException(
            status_code=409,
            detail="Set by a SPECTRAX_ environment variable on the server, which overrides "
            f"saved settings: {', '.join(blocked)}. Nothing was saved.",
        )


# Plain ``def``: file access and the overlay lock block, so these run in the threadpool.
def read_settings(
    running: SpectraXSettings = Depends(get_settings),
    config_file: Optional[Path] = Depends(get_config_file),
    _principal: AuthPrincipal = Depends(require_admin),
):
    """Saved settings, which differ from the running ones until a restart."""
    try:
        return _state(running, config_file)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise _storage_error(exc) from exc


def change_settings(
    patch: SettingsPatch,
    running: SpectraXSettings = Depends(get_settings),
    config_file: Optional[Path] = Depends(get_config_file),
    principal: AuthPrincipal = Depends(require_admin),
):
    """Save the given fields. They apply after a restart; other fields stay as they are."""
    changes = patch.model_dump(exclude_unset=True)
    names = _leaves(changes)
    try:
        _reject_locked(names, config_file)
        if names:
            update_setup_overlay(changes, check=_check_memory)
            logger.info("Settings saved by %r: %s", principal.subject, ", ".join(names))
        return _state(running, config_file)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise _storage_error(exc) from exc
