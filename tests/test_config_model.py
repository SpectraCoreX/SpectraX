"""Unit tests for pydantic-settings SpectraXSettings (Phase 2)."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from spectrax.config import (
    SpectraXSettings,
    load_settings,
)
from spectrax.paths import default_config_path, project_root


pytestmark = pytest.mark.unit


def test_load_settings_from_repo_example():
    path = default_config_path()
    settings = load_settings(path)
    assert settings.network.bind == "127.0.0.1"
    assert settings.detection.port == 8080
    assert 0.0 <= settings.detection.confidence <= 1.0
    assert settings.recording.codec == "avc1"


def test_defaults_without_file():
    settings = load_settings(None)
    assert settings.network.bind == "127.0.0.1"
    assert settings.detection.enabled is True
    assert settings.mediamtx.managed is True
    assert settings.recording.record_objects is None  # all
    assert settings.detection.filters.classes is None  # all when default


def test_empty_list_classes_become_none(tmp_path: Path):
    cfg = tmp_path / "spectrax.yml"
    cfg.write_text(
        """
cameras: [video/cam]
detection:
  filters:
    classes: []
recording:
  record_objects: []
""",
        encoding="utf-8",
    )
    settings = load_settings(cfg)
    assert settings.detection.filters.classes is None
    assert settings.recording.record_objects is None


def test_invalid_confidence_rejected(tmp_path: Path):
    cfg = tmp_path / "bad.yml"
    cfg.write_text(
        """
detection:
  confidence: 1.5
""",
        encoding="utf-8",
    )
    with pytest.raises(ValidationError):
        load_settings(cfg)


def test_env_override_api_port(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    cfg = tmp_path / "spectrax.yml"
    cfg.write_text("detection:\n  port: 8080\n", encoding="utf-8")
    monkeypatch.setenv("SPECTRAX_DETECTION__PORT", "9090")
    settings = load_settings(cfg)
    assert settings.detection.port == 9090
    monkeypatch.delenv("SPECTRAX_DETECTION__PORT", raising=False)


def test_recordings_dir_expands_home():
    settings = SpectraXSettings()
    path = settings.recording.expanded_recordings_dir()
    assert "~" not in path
    assert path.endswith("video-feed-recordings") or "video-feed-recordings" in path


BAD_CAMERAS = [
    "rtsp://user:hunter2@10.0.0.2/a",
    "user:hunter2@host/a",
    "cam?token=hunter2",
    "//u:hunter2/h",
    "cam\nhunter2",
    "",
]


@pytest.mark.parametrize("bad", BAD_CAMERAS)
def test_camera_that_is_not_a_plain_name_is_rejected_without_printing_it(bad):
    with pytest.raises(ValidationError) as exc:
        SpectraXSettings(cameras=["video/ok", bad])
    message = str(exc.value)
    assert "camera 2 " in message
    assert "letters, digits, - and _" in message
    assert "hunter2" not in message


@pytest.mark.parametrize(
    "cameras", ["rtsp://u:hunter2@h/a", [{"url": "hunter2"}], {"a": "hunter2"}]
)
def test_camera_type_errors_do_not_print_the_value(cameras):
    with pytest.raises(ValidationError) as exc:
        SpectraXSettings(cameras=cameras)
    assert "hunter2" not in str(exc.value)


def test_valid_cameras_load_exactly_as_written(monkeypatch: pytest.MonkeyPatch):
    # No added prefix and no uniqueness rule, unlike `spectrax setup`.
    cameras = ["iphone", "video/iphone", "video/iphone", "a/b/c_1-2"]
    assert SpectraXSettings(cameras=cameras).cameras == cameras
    assert SpectraXSettings(cameras=[]).cameras == []
    monkeypatch.setenv("SPECTRAX_CAMERAS", '["iphone", "garden/back"]')
    assert load_settings(None).cameras == ["iphone", "garden/back"]
    monkeypatch.setenv("SPECTRAX_CAMERAS", '["cam?token=hunter2"]')
    with pytest.raises(ValidationError, match="camera 1 ") as exc:
        load_settings(None)
    assert "hunter2" not in str(exc.value)


def test_crash_output_does_not_dump_variables(tmp_path):
    """Typer prints local variables with a traceback by default, config and passwords included."""
    broken = tmp_path / "broken.yml"
    broken.write_text("cameras: ['cam?token=hunter2'\n")
    code = "from spectrax.cli import app; app()"
    result = subprocess.run(
        [sys.executable, "-c", code, "serve", "--config", str(broken)],
        capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 1
    assert "hunter2" not in result.stdout + result.stderr


@pytest.mark.parametrize("doc", ["README.md", "docs/CONFIGURATION_GUIDE.md", "models/README.md"])
def test_config_examples_in_the_docs_load(doc):
    text = (project_root() / doc).read_text(encoding="utf-8")
    examples = [yaml.safe_load(block) for block in re.findall(r"```yaml\n(.*?)```", text, re.S)]
    assert examples
    for example in examples:
        SpectraXSettings(**example)
