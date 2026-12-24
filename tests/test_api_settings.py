"""GET/PATCH /api/v1/system/settings: editing rules, locks and the setup.yml overlay."""

from __future__ import annotations

import json
import stat
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from spectrax import config
from spectrax import credentials as creds
from spectrax.app import create_app
from spectrax.paths import setup_overlay_path
from spectrax.secrets import MemorySecretsStore

pytestmark = pytest.mark.api

URL = "/api/v1/system/settings"

BASE = """\
cameras: [video/iphone]
detection: {confidence: 0.7, model: yolov8l.pt}
recording: {record_objects: [person, car]}
security: {tls_key: /private/server.key}
"""

EDITABLE = {
    "cameras",
    "detection.enabled",
    "detection.confidence",
    "detection.resolution.width",
    "detection.resolution.height",
    "detection.model",
    "recording.enabled",
    "recording.min_confidence",
    "recording.pre_buffer_seconds",
    "recording.post_buffer_seconds",
    "recording.max_storage_gb",
    "recording.record_objects",
}


@pytest.fixture
def base_config(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "spectrax.yml"
    path.write_text(BASE)
    monkeypatch.setattr(config, "default_config_path", lambda: path)
    return path


def make_client(config_file: Path | None = None, scope: str = "admin", **kwargs) -> TestClient:
    """A freshly started server: its running settings are what the files say now."""
    store = MemorySecretsStore()
    app = create_app(
        settings=config.load_settings_or_default(config_file),
        secrets=store,
        config_file=config_file,
    )
    key = creds.create_api_key(store, "test", scope=scope)
    return TestClient(app, headers={"Authorization": f"Bearer {key}"}, **kwargs)


@pytest.fixture
def client(base_config, tmp_path, monkeypatch) -> TestClient:
    monkeypatch.setattr("spectrax.utils.models_dir", lambda: tmp_path / "no-models")
    return make_client()


def overlay() -> dict:
    return yaml.safe_load(setup_overlay_path().read_text())


def assert_error(response, status: int, code: str, *mentions: str) -> str:
    assert response.status_code == status, response.text
    body = response.json()
    assert set(body) == {"error"}
    assert body["error"]["code"] == code
    for text in mentions:
        assert text in body["error"]["message"]
    return body["error"]["message"]


# --- auth --------------------------------------------------------------------


@pytest.mark.parametrize("method", ["GET", "PATCH"])
def test_needs_admin_scope(base_config, method):
    reader = make_client(scope="read")
    body = {"cameras": ["video/x"]}
    assert_error(reader.request(method, URL, json=body), 403, "forbidden")
    del reader.headers["Authorization"]
    assert_error(reader.request(method, URL, json=body), 401, "unauthorized")
    assert not setup_overlay_path().exists()


# --- GET ---------------------------------------------------------------------


def test_get_returns_only_editable_settings(client):
    assert client.get(URL).json() == {
        "settings": {
            "cameras": ["video/iphone"],
            "detection": {
                "enabled": True,
                "confidence": 0.7,
                "resolution": {"width": 960, "height": 540},
                "model": "yolov8l.pt",
            },
            "recording": {
                "enabled": True,
                "min_confidence": 0.5,
                "pre_buffer_seconds": 10,
                "post_buffer_seconds": 10,
                "max_storage_gb": 10.0,
                "record_objects": ["person", "car"],
            },
        },
        "locked": {},
        "restart_required": False,
        "detection_models": [
            "yolov8n.pt", "yolov8s.pt", "yolov8m.pt", "yolov8l.pt", "yolov8x.pt",
        ],
        "detection_models_on_disk": [],
    }


@pytest.mark.parametrize(
    "camera",
    [
        "rtsp://user:hunter2@10.0.0.2/a",
        "user:hunter2@host/a",
        "http://h/?pw=hunter2",
        "u:hunter2%40h/a",
        "rtsp:/u:hunter2/a",
        "cam?token=hunter2",
        "//u:hunter2/h",
        "cam\nhunter2",
    ],
)
def test_hand_written_cameras_that_are_not_plain_names_are_hidden(base_config, camera):
    # Second layer: loading the config refuses such a name, so put it into a running server.
    client = make_client(scope="read")
    running = client.app.state.settings.model_copy(update={"cameras": [camera, "video/ok"]})
    client.app.state.settings = running
    response = client.get("/api/v1/system/config")
    assert "hunter2" not in response.text
    assert response.json()["cameras"] == ["***", "video/ok"]
    assert running.cameras == [camera, "video/ok"]

    # Written to the file while the server runs: an error, and a new list repairs it.
    client = make_client()
    base_config.write_text(yaml.safe_dump({"cameras": [camera, "video/ok"]}))
    response = client.get(URL)
    assert_error(response, 500, "internal_server_error", "spectrax doctor")
    assert "hunter2" not in response.text
    response = client.patch(URL, json={"cameras": ["video/ok"]})
    assert response.status_code == 200
    assert response.json()["settings"]["cameras"] == ["video/ok"]


def test_detection_models_on_disk_are_listed(base_config, tmp_path, monkeypatch):
    models_dir = tmp_path / "models"
    models_dir.mkdir()
    (models_dir / "yolov8n.pt").write_bytes(b"weights")
    (models_dir / "custom.pt").write_bytes(b"weights")
    (models_dir / "yolov8s.pt").mkdir()  # not a file, so nothing to load
    monkeypatch.setattr("spectrax.utils.models_dir", lambda: models_dir)
    workdir = tmp_path / "cwd"
    workdir.mkdir()
    monkeypatch.chdir(workdir)
    client = make_client()
    assert client.get(URL).json()["detection_models_on_disk"] == ["yolov8n.pt"]
    # The detector also loads from the working directory, where downloads land.
    (workdir / "yolov8x.pt").write_bytes(b"weights")
    state = client.patch(URL, json={"detection": {"model": "yolov8m.pt"}}).json()
    assert state["detection_models_on_disk"] == ["yolov8n.pt", "yolov8x.pt"]


def test_cross_origin_patch_is_not_allowed_by_cors(client):
    response = client.options(
        URL,
        headers={"Origin": "http://localhost:8080", "Access-Control-Request-Method": "PATCH"},
    )
    assert response.status_code != 200
    assert "PATCH" not in response.headers.get("access-control-allow-methods", "")


# --- PATCH -------------------------------------------------------------------


def test_patch_saves_only_the_changes_and_get_shows_them_before_restart(client, base_config):
    body = {
        "cameras": ["video/front", "garden/back"],
        "detection": {"resolution": {"width": 1280}, "model": "yolov8n.pt"},
        "recording": {"max_storage_gb": 25},
    }
    response = client.patch(URL, json=body)
    assert response.status_code == 200, response.text
    state = response.json()
    assert state["restart_required"] is True
    assert state["settings"]["cameras"] == ["video/front", "garden/back"]
    assert state["settings"]["detection"] == {
        "enabled": True,
        "confidence": 0.7,
        "resolution": {"width": 1280, "height": 540},
        "model": "yolov8n.pt",
    }
    assert client.get(URL).json() == state
    assert overlay() == body
    assert base_config.read_text() == BASE  # the tracked file is never written
    assert client.app.state.settings.cameras == ["video/iphone"]  # running one is untouched

    restarted = make_client().get(URL).json()
    assert restarted == {**state, "restart_required": False}


def test_patch_back_to_the_running_values_needs_no_restart(client):
    client.patch(URL, json={"detection": {"confidence": 0.2}})
    state = client.patch(URL, json={"detection": {"confidence": 0.7}}).json()
    assert state["restart_required"] is False


def test_patch_merges_sections_and_replaces_lists(client):
    client.patch(URL, json={"cameras": ["video/a", "video/b"], "detection": {"enabled": False}})
    client.patch(URL, json={"cameras": ["video/c"], "detection": {"confidence": 0.1}})
    assert overlay() == {
        "cameras": ["video/c"],
        "detection": {"enabled": False, "confidence": 0.1},
    }


@pytest.mark.parametrize("everything", [None, []])
def test_record_objects_can_be_reset_to_all(client, everything):
    state = client.patch(URL, json={"recording": {"record_objects": everything}}).json()
    assert state["settings"]["recording"]["record_objects"] is None
    assert make_client().get(URL).json()["settings"]["recording"]["record_objects"] is None


def test_plain_camera_name_gets_the_setup_prefix(client):
    state = client.patch(URL, json={"cameras": ["iphone2"]}).json()
    assert state["settings"]["cameras"] == ["video/iphone2"]


@pytest.mark.parametrize("body", [{}, {"detection": {}}])
def test_empty_patch_writes_nothing(client, body):
    assert client.patch(URL, json=body).status_code == 200
    assert not setup_overlay_path().exists()


def test_overlay_is_private_and_leaves_no_temp_file(client):
    client.patch(URL, json={"cameras": ["video/a"]})
    path = setup_overlay_path()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not list(path.parent.glob("*.tmp"))


# --- rejected input ----------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"network": {"bind": "0.0.0.0"}}, "network"),
        ({"security": {"use_tls": False}}, "security"),
        ({"mediamtx": {"managed": False}}, "mediamtx"),
        ({"password": "x"}, "password"),
        ({"detection": {"port": 1}}, "detection.port"),
        ({"detection": {"filters": {"classes": []}}}, "detection.filters"),
        ({"detection": {"resolution": {"depth": 3}}}, "detection.resolution.depth"),
        ({"recording": {"codec": "mp4v"}}, "recording.codec"),
        ({"recording": {"recordings_dir": "/etc"}}, "recording.recordings_dir"),
        # ranges
        ({"detection": {"confidence": 1.01}}, "detection.confidence"),
        ({"detection": {"confidence": -0.1}}, "detection.confidence"),
        ({"detection": {"resolution": {"width": 0}}}, "detection.resolution.width"),
        ({"detection": {"resolution": {"height": 100000}}}, "detection.resolution.height"),
        ({"recording": {"min_confidence": 2}}, "recording.min_confidence"),
        ({"recording": {"pre_buffer_seconds": -1}}, "recording.pre_buffer_seconds"),
        ({"recording": {"pre_buffer_seconds": 61}}, "recording.pre_buffer_seconds"),
        ({"recording": {"post_buffer_seconds": 0}}, "recording.post_buffer_seconds"),
        ({"recording": {"max_storage_gb": 0}}, "recording.max_storage_gb"),
        # types: no coercion, no null except record_objects
        ({"detection": {"confidence": True}}, "detection.confidence"),
        ({"detection": {"confidence": "0.5"}}, "detection.confidence"),
        ({"detection": {"confidence": None}}, "detection.confidence"),
        ({"detection": {"enabled": "yes"}}, "detection.enabled"),
        ({"detection": None}, "detection"),
        ({"cameras": None}, "cameras"),
        ({"cameras": "video/a"}, "cameras"),
        ({"recording": {"pre_buffer_seconds": 1.5}}, "recording.pre_buffer_seconds"),
        ({"recording": {"record_objects": [""]}}, "recording.record_objects"),
        ({"recording": {"record_objects": ["a\nb"]}}, "recording.record_objects"),
        ({"recording": {"record_objects": ["x" * 65]}}, "recording.record_objects"),
        ([], "body"),
        # models: a .pt file can run code, so only known names
        ({"detection": {"model": "/tmp/evil.pt"}}, "detection.model"),
        ({"detection": {"model": "../yolov8n.pt"}}, "detection.model"),
        ({"detection": {"model": "evil.pt"}}, "detection.model"),
    ],
)
def test_patch_rejects_bad_input(client, body, field):
    # A valid change in the same request must not be saved either.
    if isinstance(body, dict) and "cameras" not in body:
        body = {**body, "cameras": ["video/valid"]}
    assert_error(client.patch(URL, json=body), 422, "unprocessable_entity", field)
    assert not setup_overlay_path().exists()


@pytest.mark.parametrize("number", ["NaN", "Infinity", "-Infinity"])
@pytest.mark.parametrize(
    ("section", "field"), [("detection", "confidence"), ("recording", "max_storage_gb")]
)
def test_patch_rejects_non_finite_numbers(client, number, section, field):
    raw = f'{{"{section}": {{"{field}": {number}}}}}'
    response = client.patch(URL, content=raw, headers={"Content-Type": "application/json"})
    assert_error(response, 422, "unprocessable_entity", field)


@pytest.mark.parametrize(
    "cameras",
    [[], [""], ["/a"], ["a/"], ["a//b"], ["../x"], ["~a"], ["a b"], ["a,b"], ["a?b"], ["a\n"],
     ["caf\u00e9"], ["rtsp://u:p@h/x"], ["a", "video/a"], ["a", "A"], ["garden/a", "video/a"],
     ["x" * 129], [f"c{i}" for i in range(65)], [1]],
)
def test_patch_checks_camera_names_like_setup(client, cameras):
    assert_error(client.patch(URL, json={"cameras": cameras}), 422, "unprocessable_entity")
    assert not setup_overlay_path().exists()


# --- locks -------------------------------------------------------------------


def test_env_var_locks_only_its_field(base_config, monkeypatch):
    monkeypatch.setenv("SPECTRAX_DETECTION__CONFIDENCE", "0.9")
    monkeypatch.setenv("SPECTRAX_DETECTION__PORT", "9000")  # not editable, so not listed
    client = make_client()
    state = client.get(URL).json()
    assert state["locked"] == {"detection.confidence": "env"}
    assert state["settings"]["detection"]["confidence"] == 0.9
    assert state["restart_required"] is False

    body = {"detection": {"confidence": 0.5, "enabled": False}}
    message = assert_error(client.patch(URL, json=body), 409, "conflict", "detection.confidence")
    assert "detection.enabled" not in message
    assert not setup_overlay_path().exists()
    assert client.patch(URL, json={"detection": {"enabled": False}}).status_code == 200


def test_json_and_lowercase_env_vars_lock_too(base_config, monkeypatch):
    monkeypatch.setenv("SPECTRAX_DETECTION", json.dumps({"resolution": {"width": 640}}))
    monkeypatch.setenv("spectrax_cameras", '["video/env"]')
    client = make_client()
    assert client.get(URL).json()["locked"] == {
        "cameras": "env",
        "detection.resolution.width": "env",
    }
    body = {"detection": {"resolution": {"width": 800, "height": 600}}}
    assert_error(client.patch(URL, json=body), 409, "conflict", "detection.resolution.width")


def test_config_flag_locks_everything(base_config, tmp_path, monkeypatch):
    monkeypatch.setenv("SPECTRAX_CAMERAS", '["video/env"]')
    explicit = tmp_path / "mine.yml"
    explicit.write_text("detection: {confidence: 0.11}\n")
    config.write_setup_overlay(["video/ignored"], "127.0.0.1")
    before = setup_overlay_path().read_text()

    client = make_client(config_file=explicit)
    state = client.get(URL).json()
    assert state["settings"]["detection"]["confidence"] == 0.11
    assert set(state["locked"]) == EDITABLE
    assert state["locked"].pop("cameras") == "env"
    assert set(state["locked"].values()) == {"config_file"}

    response = client.patch(URL, json={"detection": {"enabled": False}})
    message = assert_error(response, 409, "conflict", "--config", "detection.enabled")
    assert str(tmp_path) not in message
    assert setup_overlay_path().read_text() == before
    assert explicit.read_text() == "detection: {confidence: 0.11}\n"


# --- damaged files and concurrency -------------------------------------------


@pytest.mark.parametrize("broken", ["detection: {confidence: secret9}\n", "a: [secret9\n", "- 1\n"])
def test_unreadable_saved_settings_give_a_clean_error(client, base_config, broken):
    base_config.write_text(broken)
    for response in (client.get(URL), client.patch(URL, json={"cameras": ["video/a"]})):
        message = assert_error(response, 500, "internal_server_error", "spectrax doctor")
        assert "secret9" not in message and str(base_config.parent) not in message
    assert not setup_overlay_path().exists()


def test_failed_write_keeps_the_old_file(client, monkeypatch):
    client.patch(URL, json={"cameras": ["video/a"]})
    before = setup_overlay_path().read_text()

    def full_disk(*_args):
        raise OSError("No space left on /private/disk")

    files = sorted(setup_overlay_path().parent.iterdir())
    monkeypatch.setattr(config.os, "fsync", full_disk)
    message = assert_error(
        client.patch(URL, json={"cameras": ["video/b"]}), 500, "internal_server_error"
    )
    assert "/private/disk" not in message
    assert setup_overlay_path().read_text() == before
    assert sorted(setup_overlay_path().parent.iterdir()) == files  # no temp file left


@pytest.mark.parametrize("name", ["setup.tmp", "setup.lock"])
def test_planted_symlink_does_not_touch_its_target(client, tmp_path, name):
    victim = tmp_path / "victim"
    victim.write_text("precious")
    setup_overlay_path().with_name(name).symlink_to(victim)
    client.patch(URL, json={"cameras": ["video/a"]})
    assert victim.read_text() == "precious"


# --- combined memory limit ---------------------------------------------------

UHD = {"width": 3840, "height": 2160}  # 5 s of pre-buffer fits in 4 GiB, 6 s does not


def test_patch_over_the_memory_limit_is_rejected(client):
    body = {
        "cameras": [f"video/c{i}" for i in range(64)],
        "detection": {"resolution": UHD},
        "recording": {"pre_buffer_seconds": 60},
    }
    message = assert_error(client.patch(URL, json=body), 422, "unprocessable_entity")
    for hint in ("resolution", "pre-buffer", "cameras"):
        assert hint in message
    assert not setup_overlay_path().exists()


def test_memory_limit_counts_what_is_already_saved(client):
    fits = {"detection": {"resolution": UHD}, "recording": {"pre_buffer_seconds": 5}}
    assert client.patch(URL, json=fits).status_code == 200
    before = setup_overlay_path().read_text()
    for body in ({"recording": {"pre_buffer_seconds": 6}}, {"cameras": ["video/a", "video/b"]}):
        assert_error(client.patch(URL, json=body), 422, "unprocessable_entity")
    assert setup_overlay_path().read_text() == before


@pytest.mark.parametrize("section", ["detection", "recording"])
def test_memory_limit_applies_when_buffering_is_switched_on(client, section):
    body = {"detection": {"resolution": UHD}, "recording": {"pre_buffer_seconds": 60}}
    body[section]["enabled"] = False  # no frames are buffered
    assert client.patch(URL, json=body).status_code == 200
    switch_on = client.patch(URL, json={section: {"enabled": True}})
    assert_error(switch_on, 422, "unprocessable_entity")


def test_config_already_over_the_memory_limit_stays_editable(base_config):
    base_config.write_text(
        yaml.safe_dump(
            {
                "cameras": ["video/a", "video/b"],
                "detection": {"resolution": UHD},
                "recording": {"pre_buffer_seconds": 30},
            }
        )
    )
    client = make_client()
    for body in (
        {"detection": {"confidence": 0.3}},  # unrelated
        {"cameras": ["video/x", "video/y"]},  # same size
        {"recording": {"pre_buffer_seconds": 20}},  # smaller, still over
    ):
        assert client.patch(URL, json=body).status_code == 200
    body = {"recording": {"pre_buffer_seconds": 21}}
    assert_error(client.patch(URL, json=body), 422, "unprocessable_entity")


def test_memory_limit_uses_env_values(base_config, monkeypatch):
    monkeypatch.setenv("SPECTRAX_RECORDING__PRE_BUFFER_SECONDS", "60")
    response = make_client().patch(URL, json={"detection": {"resolution": UHD}})
    assert_error(response, 422, "unprocessable_entity")


def test_patch_can_repair_an_invalid_saved_value(client, base_config):
    base_config.write_text("detection: {confidence: 7}\n")
    assert client.patch(URL, json={"detection": {"confidence": 0.5}}).status_code == 200


def test_concurrent_patches_all_survive(client, monkeypatch):
    # Widen the window between reading and writing the overlay.
    read = config._read_yaml

    def slow_read(path):
        import time

        data = read(path)
        time.sleep(0.02)
        return data

    monkeypatch.setattr(config, "_read_yaml", slow_read)
    bodies = [
        {"cameras": ["video/a"]},
        {"detection": {"enabled": False}},
        {"detection": {"confidence": 0.3}},
        {"detection": {"resolution": {"width": 640}}},
        {"detection": {"resolution": {"height": 480}}},
        {"recording": {"enabled": False}},
        {"recording": {"min_confidence": 0.6}},
        {"recording": {"pre_buffer_seconds": 3}},
    ]
    with ThreadPoolExecutor(len(bodies)) as pool:
        results = list(pool.map(lambda body: client.patch(URL, json=body).status_code, bodies))
    assert results == [200] * len(bodies)
    assert overlay() == {
        "cameras": ["video/a"],
        "detection": {
            "enabled": False, "confidence": 0.3, "resolution": {"width": 640, "height": 480},
        },
        "recording": {"enabled": False, "min_confidence": 0.6, "pre_buffer_seconds": 3},
    }
