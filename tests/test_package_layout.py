"""Layout / packaging smoke tests (Phase 1)."""

from __future__ import annotations

from pathlib import Path

import pytest

from spectrax import __version__
from spectrax.paths import (
    default_config_path,
    default_tls_paths,
    models_dir,
    project_root,
)


@pytest.mark.unit
def test_package_version():
    assert __version__ == "0.2.0"


@pytest.mark.unit
def test_templates_packaged():
    import spectrax

    templates = Path(spectrax.__file__).resolve().parent / "templates"
    assert templates.is_dir()
    for name in ("login.html", "viewer.html", "recordings.html"):
        assert (templates / name).is_file(), f"missing template {name}"


@pytest.mark.unit
def test_project_root_finds_pyproject():
    root = project_root()
    assert (root / "pyproject.toml").is_file()
    text = (root / "pyproject.toml").read_text(encoding="utf-8")
    assert 'name = "spectrax"' in text


@pytest.mark.unit
def test_default_config_path_is_spectrax_yml():
    path = default_config_path()
    assert path.name == "spectrax.yml"
    assert path.is_file()


@pytest.mark.unit
def test_models_dir_under_project_root():
    assert models_dir() == project_root() / "models"


@pytest.mark.unit
def test_default_tls_paths_under_project_root():
    key, cert = default_tls_paths()
    root = project_root()
    assert key == root / "server.key"
    assert cert == root / "server.crt"


@pytest.mark.unit
def test_keychain_service_unchanged():
    """Renaming the package must not invalidate existing keychain secrets."""
    from spectrax.constants import KEYCHAIN_SERVICE

    assert KEYCHAIN_SERVICE == "video-feed-mediamtx"


@pytest.mark.unit
def test_resolve_model_path_uses_models_dir(tmp_path, monkeypatch):
    from spectrax import utils as utils_mod

    fake_root = tmp_path / "repo"
    models = fake_root / "models"
    models.mkdir(parents=True)
    weight = models / "yolov8n.pt"
    weight.write_bytes(b"fake")

    monkeypatch.setattr(utils_mod, "models_dir", lambda: models)
    assert utils_mod.resolve_model_path("yolov8n.pt") == str(weight)
    # Still a path in models/, because Ultralytics downloads to the path it is given.
    assert utils_mod.resolve_model_path("missing.pt") == str(models / "missing.pt")


@pytest.fixture
def planted(tmp_path, monkeypatch):
    """A model file in the working directory and an empty models/ directory."""
    from spectrax import utils as utils_mod

    workdir = tmp_path / "cwd"
    workdir.mkdir()
    (workdir / "yolov8n.pt").write_bytes(b"planted")
    monkeypatch.chdir(workdir)
    monkeypatch.setattr(utils_mod, "models_dir", lambda: tmp_path / "models")
    return workdir / "yolov8n.pt"


@pytest.mark.unit
def test_model_in_the_working_directory_needs_an_explicit_path(planted, tmp_path):
    from spectrax.utils import resolve_model_path

    assert resolve_model_path("yolov8n.pt") == str(tmp_path / "models" / "yolov8n.pt")
    assert Path(resolve_model_path("./yolov8n.pt")).samefile(planted)
    assert Path(resolve_model_path("../cwd/yolov8n.pt")).samefile(planted)
    assert resolve_model_path(str(planted)) == str(planted)
    assert resolve_model_path("weights/missing.pt") == "weights/missing.pt"


@pytest.mark.detection
def test_detector_downloads_a_missing_model_into_models_dir(planted, tmp_path, monkeypatch):
    """Runs the real Ultralytics lookup, up to the download."""
    for module in ("cv2", "supervision", "ultralytics"):
        pytest.importorskip(module)
    from ultralytics.utils import downloads

    from spectrax.detection.config import DetectorConfig
    from spectrax.detection.detector import DetectorManager

    targets = []

    def no_download(url, file, **_kwargs):
        targets.append(file)
        raise ConnectionError("offline")

    monkeypatch.setattr(downloads, "safe_download", no_download)
    with pytest.raises(ConnectionError):
        DetectorManager().add_detector("rtsp://h/a", DetectorConfig(model_path="yolov8n.pt"))
    assert targets == [tmp_path / "models" / "yolov8n.pt"]
