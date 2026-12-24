"""/api/v1 module contract: auth, response models, error envelope, legacy parity.

Runs in the slim web-test env: fakes stand in for the detector manager, and
a real ``RecordingsAPI`` sits on a temp SQLite file. No cv2/torch imports.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from spectrax import credentials as creds_mod
from spectrax.api import models
from spectrax.events import EventBus
from spectrax.recording.db import RecordingsAPI
from spectrax.routes.auth import LoginResponse
from tests.conftest import create_test_app

pytestmark = pytest.mark.api

PASSWORD = "test-password-123"

_STATUS = {
    "running": True,
    "online": True,
    "fps": 12.5,
    "source": "rtsps://***@host:8554/cam1",
    "model": "yolov8n.pt",
    "resolution": (960, 540),
    "detections": 2,
    "buffer_usage": 0.1,
    "tracking_enabled": True,
}


class FakeDetector:
    source_url = "rtsps://user:pass@host:8554/cam1"

    def get_name(self) -> str:
        return "cam1"

    def _mask_credentials(self, url: str) -> str:
        return "rtsps://***@host:8554/cam1"


class FakeDetectorManager:
    """Minimal stand-in for ``DetectorManager`` (no cv2)."""

    default_detector_id = "cam1"

    def get_detector(self, detector_id: Optional[str] = None) -> Any:
        return FakeDetector() if detector_id in (None, "cam1") else None

    def get_all_detectors(self) -> dict[str, Any]:
        return {"cam1": FakeDetector()}

    def get_detector_status(self, detector_id: Optional[str] = None) -> dict:
        if detector_id is not None:
            return dict(_STATUS) if detector_id == "cam1" else {"error": "Detector not found"}
        return {"cam1": {"name": "cam1", **_STATUS}}

    def get_frame_jpeg(self, detector_id: Optional[str] = None) -> bytes:
        return b"\xff\xd8fake-jpeg\xff\xd9"

    def stop_all(self) -> None:
        return None


def _seed_db(db_path: str, rec_dir: Path) -> RecordingsAPI:
    api = RecordingsAPI(db_path=db_path)
    api.db_conn.execute(
        """
        CREATE TABLE IF NOT EXISTS recordings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp DATETIME NOT NULL,
            stream_id TEXT NOT NULL,
            stream_name TEXT NOT NULL,
            file_path TEXT NOT NULL,
            duration REAL NOT NULL,
            objects_detected TEXT NOT NULL,
            thumbnail_path TEXT,
            confidence REAL NOT NULL,
            retained BOOLEAN DEFAULT 1,
            tracker_ids TEXT
        )
        """
    )
    clip = rec_dir / "cam1_clip.mp4"
    thumb = rec_dir / "cam1_clip.jpg"
    clip.write_bytes(b"fake-mp4")
    thumb.write_bytes(b"fake-jpg")
    api.db_conn.execute(
        "INSERT INTO recordings (timestamp, stream_id, stream_name, file_path, duration,"
        " objects_detected, thumbnail_path, confidence, retained, tracker_ids)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)",
        (
            "2026-12-01T10:00:00",
            "cam1",
            "cam1",
            str(clip),
            12.0,
            json.dumps([{"class": "person", "confidence": 0.9, "tracker_id": 7}]),
            str(thumb),
            0.9,
            json.dumps([7]),
        ),
    )
    api.db_conn.commit()
    return api


@pytest.fixture
def v1_client(test_recordings_dir, test_db_path):
    api = _seed_db(test_db_path, Path(test_recordings_dir))
    app = create_test_app(
        recordings_dir=test_recordings_dir,
        recordings_api=api,
        admin_password=PASSWORD,
    )
    app.state.detector_manager = FakeDetectorManager()
    with TestClient(app) as client:
        yield client
    api.close()


def _bearer(client: TestClient, scope: str) -> dict[str, str]:
    raw = creds_mod.create_api_key(client.app.state.secrets, f"{scope}-key", scope=scope)
    return {"Authorization": f"Bearer {raw}"}


# (path, response model) for every v1 JSON GET endpoint.
JSON_GETS = [
    ("/api/v1/streams", models.StreamList),
    ("/api/v1/streams/cam1", models.Stream),
    ("/api/v1/recordings", models.RecordingList),
    ("/api/v1/recordings/1", models.Recording),
    ("/api/v1/stats/objects", models.ObjectStatsResponse),
    ("/api/v1/stats/time", models.TimeStatsResponse),
    ("/api/v1/stats/streams/cam1", models.StreamRecordingStats),
    ("/api/v1/stats/summary", models.RecordingSummary),
    ("/api/v1/system/health", models.Health),
    ("/api/v1/system/status", models.SystemStatus),
    ("/api/v1/system/config", models.RedactedConfig),
]

MEDIA_GETS = [
    ("/api/v1/streams/cam1/snapshot.jpg", "image/jpeg"),
    ("/api/v1/recordings/1/video", "video/mp4"),
    ("/api/v1/recordings/1/thumbnail", "image/jpeg"),
]

ALL_PROTECTED = (
    [("GET", p) for p, _ in JSON_GETS]
    + [("GET", p) for p, _ in MEDIA_GETS]
    + [
        ("GET", "/api/v1/streams/cam1/live.mjpeg"),
        ("DELETE", "/api/v1/recordings/1"),
        ("POST", "/api/v1/auth/logout"),
    ]
)


def _assert_envelope(body: dict, code: str) -> None:
    assert set(body) == {"error"}
    assert body["error"]["code"] == code
    assert isinstance(body["error"]["message"], str) and body["error"]["message"]


# --- auth -----------------------------------------------------------------


@pytest.mark.parametrize("method,path", ALL_PROTECTED)
def test_v1_requires_auth(v1_client, method, path):
    r = v1_client.request(method, path)
    assert r.status_code == 401
    _assert_envelope(r.json(), "unauthorized")


def test_v1_browser_accept_gets_401_not_redirect(v1_client):
    r = v1_client.get(
        "/api/v1/recordings", headers={"Accept": "text/html"}, follow_redirects=False
    )
    assert r.status_code == 401


def test_v1_invalid_bearer_rejected(v1_client):
    r = v1_client.get("/api/v1/streams", headers={"Authorization": "Bearer sx_nope"})
    assert r.status_code == 401
    _assert_envelope(r.json(), "unauthorized")


def test_v1_login_is_public_and_sets_session(v1_client):
    r = v1_client.post("/api/v1/auth/login", json={"password": PASSWORD})
    assert r.status_code == 200
    LoginResponse.model_validate(r.json())
    assert v1_client.get("/api/v1/streams").status_code == 200
    assert v1_client.get("/api/streams").status_code == 200  # same cookie on legacy


def test_v1_login_wrong_password_envelope(v1_client):
    r = v1_client.post("/api/v1/auth/login", json={"password": "wrong-password"})
    assert r.status_code == 401
    _assert_envelope(r.json(), "unauthorized")


def test_v1_logout_clears_session(v1_client):
    v1_client.post("/api/v1/auth/login", json={"password": PASSWORD})
    r = v1_client.post("/api/v1/auth/logout")
    assert r.status_code == 200
    models.LogoutResponse.model_validate(r.json())
    assert v1_client.get("/api/v1/streams").status_code == 401


def test_v1_read_key_cannot_delete(v1_client):
    r = v1_client.delete("/api/v1/recordings/1", headers=_bearer(v1_client, "read"))
    assert r.status_code == 403
    _assert_envelope(r.json(), "forbidden")


def test_v1_admin_key_deletes(v1_client):
    headers = _bearer(v1_client, "admin")
    r = v1_client.delete("/api/v1/recordings/1", headers=headers)
    assert r.status_code == 200
    models.DeleteResult.model_validate(r.json())
    r = v1_client.get("/api/v1/recordings/1", headers=headers)
    assert r.status_code == 404
    _assert_envelope(r.json(), "not_found")


# --- response models ------------------------------------------------------


@pytest.mark.parametrize("path,model", JSON_GETS)
def test_v1_json_endpoint_matches_model(v1_client, path, model):
    r = v1_client.get(path, headers=_bearer(v1_client, "read"))
    assert r.status_code == 200, r.text
    model.model_validate(r.json())


@pytest.mark.parametrize("path,content_type", MEDIA_GETS)
def test_v1_media_endpoint(v1_client, path, content_type):
    r = v1_client.get(path, headers=_bearer(v1_client, "read"))
    assert r.status_code == 200
    assert r.headers["content-type"].startswith(content_type)
    assert r.content


def test_v1_payloads_carry_ids_and_hide_server_paths(v1_client):
    headers = _bearer(v1_client, "read")
    streams = v1_client.get("/api/v1/streams", headers=headers).json()
    assert [s["id"] for s in streams["streams"]] == ["cam1"]
    assert streams["default_stream"] == "cam1"
    rec = v1_client.get("/api/v1/recordings/1", headers=headers).json()
    assert "file_path" not in rec and "thumbnail_path" not in rec and "file_url" not in rec
    config = v1_client.get("/api/v1/system/config", headers=headers).json()
    assert "security" not in config


def test_every_v1_json_route_declares_response_model(v1_client):
    from fastapi.responses import JSONResponse

    v1_routes = [
        r for r in v1_client.app.routes
        if isinstance(r, APIRoute) and r.path.startswith("/api/v1")
    ]
    assert v1_routes
    for route in v1_routes:
        is_json = route.response_class is JSONResponse or getattr(
            route.response_class, "value", None
        ) is JSONResponse
        if is_json:
            assert route.response_model is not None, route.path


# --- recordings of a camera across restarts ---------------------------------


def _add_recording(client: TestClient, stream_id: str, stream_name: str, **columns) -> None:
    row = {
        "timestamp": "2026-12-02T10:00:00",
        "stream_id": stream_id,
        "stream_name": stream_name,
        "file_path": "/nonexistent/clip.mp4",
        "duration": 3.0,
        "objects_detected": "[]",
        "confidence": 0.8,
        **columns,
    }
    conn = client.app.state.recordings_api.db_conn
    conn.execute(
        f"INSERT INTO recordings ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
        list(row.values()),
    )
    conn.commit()


def test_v1_recordings_filter_by_stream_name(v1_client):
    _add_recording(v1_client, "run-1", "front")
    _add_recording(v1_client, "run-2", "front")
    _add_recording(v1_client, "run-2", "front-door")
    headers = _bearer(v1_client, "read")

    def query(**params) -> dict:
        r = v1_client.get("/api/v1/recordings", params=params, headers=headers)
        assert r.status_code == 200, r.text
        return r.json()

    page = query(stream_name="front", limit=1)
    assert page["total"] == 2 and len(page["recordings"]) == 1
    assert {r["stream_id"] for r in query(stream_name="front")["recordings"]} == {"run-1", "run-2"}
    assert query(stream_name="front", stream_id="run-2")["total"] == 1
    for name in ("fron", "FRONT", "front%", "' OR 1=1 --", "caf\u00e9"):  # exact, never SQL
        body = query(stream_name=name)
        assert (body["total"], body["recordings"]) == (0, [])
    assert query()["total"] == 4


def test_v1_summary_names_each_camera(v1_client):
    _add_recording(v1_client, "run-2", "front")
    r = v1_client.get("/api/v1/stats/summary", headers=_bearer(v1_client, "read"))
    assert r.json()["by_camera"] == {
        "cam1": {"count": 1, "duration_seconds": 12.0, "stream_name": "cam1"},
        "run-2": {"count": 1, "duration_seconds": 3.0, "stream_name": "front"},
    }


def test_v1_summary_size_is_what_the_recordings_use_on_disk(v1_client, tmp_path):
    def size(**params) -> int:
        r = v1_client.get("/api/v1/stats/summary", params=params, headers=headers)
        assert r.status_code == 200, r.text
        return r.json()["total_size_bytes"]

    headers = _bearer(v1_client, "read")
    seeded = len(b"fake-mp4") + len(b"fake-jpg")  # clip and thumbnail
    assert size() == seeded

    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"x" * 1000)
    _add_recording(v1_client, "run-2", "front", file_path=str(clip))
    _add_recording(v1_client, "run-2", "front")  # its file is missing
    _add_recording(v1_client, "run-2", "front", file_path=str(clip), retained=0)  # cleaned up
    assert size() == seeded + 1000
    assert size(stream_id="run-2") == 1000


# --- errors ---------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/streams/nope",
        "/api/v1/streams/nope/snapshot.jpg",
        "/api/v1/streams/nope/live.mjpeg",
        "/api/v1/recordings/999",
        "/api/v1/recordings/999/video",
        "/api/v1/does-not-exist",
    ],
)
def test_v1_not_found_envelope(v1_client, path):
    r = v1_client.get(path, headers=_bearer(v1_client, "read"))
    assert r.status_code == 404
    _assert_envelope(r.json(), "not_found")


def test_v1_validation_error_envelope(v1_client):
    r = v1_client.get("/api/v1/recordings?limit=0", headers=_bearer(v1_client, "read"))
    assert r.status_code == 422
    _assert_envelope(r.json(), "unprocessable_entity")
    assert "limit" in r.json()["error"]["message"]


def test_v1_503_envelope_without_detector(v1_client):
    v1_client.app.state.detector_manager = None
    r = v1_client.get("/api/v1/streams", headers=_bearer(v1_client, "read"))
    assert r.status_code == 503
    _assert_envelope(r.json(), "service_unavailable")


# --- legacy parity --------------------------------------------------------


def test_legacy_errors_keep_detail_shape(v1_client):
    assert v1_client.get("/api/recordings").json() == {"detail": "Authentication required"}
    headers = _bearer(v1_client, "read")
    r = v1_client.get("/api/recordings/999", headers=headers)
    assert r.status_code == 404
    assert r.json() == {"detail": "Recording 999 not found"}
    r = v1_client.get("/api/recordings?limit=0", headers=headers)
    assert r.status_code == 422
    assert "detail" in r.json()


def test_legacy_routes_still_work(v1_client):
    headers = _bearer(v1_client, "read")
    streams = v1_client.get("/api/streams", headers=headers).json()["streams"]
    assert streams[0]["name"] == "cam1" and "id" not in streams[0]
    assert streams[0]["recording_stats"]["recording_count"] == 1
    feeds = v1_client.get("/feeds", headers=headers).json()
    assert feeds["default"] == "cam1"
    assert v1_client.get("/status", headers=headers).json()["cam1"]["running"] is True
    rec = v1_client.get("/api/recordings/1", headers=headers).json()
    assert rec["file_url"] == "/recordings/cam1_clip.mp4"
    assert v1_client.get(rec["file_url"], headers=headers).status_code == 200
    for path in (
        "/api/recordings",
        "/api/recordings/stats",
        "/api/alerts",
        "/api/stats/objects",
        "/api/stats/times",
        "/video/jpeg/cam1",
    ):
        assert v1_client.get(path, headers=headers).status_code == 200, path


def test_v1_server_error_envelope_has_no_leak(v1_client, monkeypatch, test_recordings_dir):
    def boom(self, **kwargs):
        raise RuntimeError(f"sqlite failed at {test_recordings_dir}/secret.db")

    monkeypatch.setattr(RecordingsAPI, "get_recordings", boom)
    r = v1_client.get("/api/v1/recordings", headers=_bearer(v1_client, "read"))
    assert r.status_code == 500
    _assert_envelope(r.json(), "internal_server_error")
    assert test_recordings_dir not in r.text and "sqlite" not in r.text


@pytest.fixture
def broken_db_client(v1_client):
    """Every recordings query fails; server errors come back as responses."""
    v1_client.app.state.recordings_api.db_conn.execute("DROP TABLE recordings")
    headers = _bearer(v1_client, "admin")
    with TestClient(v1_client.app, headers=headers, raise_server_exceptions=False) as client:
        yield client


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/recordings"),
        ("GET", "/recordings/1"),
        ("GET", "/recordings/1/video"),
        ("GET", "/recordings/1/thumbnail"),
        ("DELETE", "/recordings/1"),
        ("GET", "/stats/objects"),
        ("GET", "/stats/time"),
        ("GET", "/stats/summary"),
        ("GET", "/stats/streams/cam1"),
    ],
)
def test_v1_database_failure_is_a_500_not_an_empty_result(broken_db_client, caplog, method, path):
    r = broken_db_client.request(method, f"/api/v1{path}")
    assert r.status_code == 500
    assert r.json() == {
        "error": {"code": "internal_server_error", "message": "Internal server error"}
    }
    assert "no such table" in caplog.text  # the details are only in the log


@pytest.mark.parametrize(
    "path",
    ["/api/recordings", "/api/recordings/1", "/api/recordings/stats", "/api/alerts",
     "/api/stats/objects", "/api/stats/times"],
)
def test_legacy_database_failure_is_a_500(broken_db_client, path):
    r = broken_db_client.get(path)
    assert r.status_code == 500
    assert r.json() == {"detail": "Internal server error"}


def test_live_streams_survive_a_database_failure(broken_db_client):
    for path in ("/api/v1/streams", "/api/streams"):
        r = broken_db_client.get(path)
        assert r.status_code == 200, path
        assert r.json()["streams"][0]["recording_stats"] is None  # unknown, not zero
    assert broken_db_client.get("/api/v1/streams/cam1").json()["recording_stats"] is None


def test_new_database_without_recordings_is_empty_not_an_error(test_recordings_dir, test_db_path):
    """With recording off, only the event bus has created the shared database file."""
    EventBus(test_db_path).close()
    api = RecordingsAPI(db_path=test_db_path)
    app = create_test_app(recordings_dir=test_recordings_dir, recordings_api=api)
    with TestClient(app) as client:
        headers = _bearer(client, "read")
        assert client.get("/api/v1/recordings", headers=headers).json()["total"] == 0
        r = client.get("/api/v1/stats/summary", headers=headers)
        assert r.json()["total_recordings"] == 0
    api.close()


@pytest.mark.parametrize(
    ("online", "status", "count"),
    [([True, True], "ok", 2), ([True, False], "degraded", 1), ([], "degraded", 0)],
)
def test_health_is_ok_only_when_every_camera_is_online(v1_client, online, status, count):
    class Manager(FakeDetectorManager):
        def get_detector_status(self, detector_id=None):
            return {str(i): {**_STATUS, "online": up} for i, up in enumerate(online)}

    v1_client.app.state.detector_manager = Manager()
    key = creds_mod.create_api_key(v1_client.app.state.secrets, "health", scope="read")
    body = v1_client.get(
        "/api/v1/system/health", headers={"Authorization": f"Bearer {key}"}
    ).json()
    assert body["status"] == status
    assert (body["streams_online"], body["streams_total"]) == (count, len(online))


def test_v1_unhandled_error_envelope(v1_client):
    class Broken(FakeDetectorManager):
        def get_detector_status(self, detector_id=None):
            raise RuntimeError("detector exploded at /secret/path")

    v1_client.app.state.detector_manager = Broken()
    with TestClient(v1_client.app, raise_server_exceptions=False) as client:
        r = client.get("/api/v1/system/status", headers=_bearer(client, "read"))
    assert r.status_code == 500
    _assert_envelope(r.json(), "internal_server_error")
    assert "/secret/path" not in r.text
