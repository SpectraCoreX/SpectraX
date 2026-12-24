"""Emit points in the CV stack: recorder (recording.completed) and detector (stream.*).

Needs the cv extra (cv2/supervision); skipped in the slim CI env.
"""

from __future__ import annotations

import pytest

pytest.importorskip("cv2")
pytest.importorskip("supervision")

import numpy as np  # noqa: E402

from spectrax.events import EventBus  # noqa: E402
from spectrax.recording.recorder import RecordingManager  # noqa: E402

pytestmark = pytest.mark.recording


def test_finalized_recording_publishes_recording_completed(test_recordings_dir):
    recorder = RecordingManager(recordings_dir=test_recordings_dir, codec="mp4v")
    bus = EventBus(recorder.get_database_path())
    recorder.event_bus = bus
    recorder.register_stream("cam1", "Cam One")
    frame = np.zeros((48, 64, 3), dtype=np.uint8)
    recorder.add_frame("cam1", frame)
    objects = [{"class": "person", "confidence": 0.9, "bbox": [1, 2, 3, 4]}]
    recorder.handle_detection("cam1", objects, 0.9, frame)
    (recording_id,) = recorder.active_recordings
    recorder._finalize_recording(recording_id)

    (event,) = bus.query(type="recording.completed")
    db_id = recorder.db_conn.execute("SELECT id FROM recordings").fetchone()[0]
    assert event["stream_id"] == "cam1"
    assert event["data"]["recording_id"] == db_id
    assert event["data"]["stream_name"] == "Cam One"
    assert event["data"]["objects"] == objects
    recorder.stop()
    bus.close()


def test_detector_publishes_stream_transitions_only(test_db_path):
    from spectrax.detection.detector import RTSPObjectDetector

    bus = EventBus(test_db_path)
    detector = RTSPObjectDetector("rtsp://u:p@host:8554/video/cam1", event_bus=bus)
    detector.running = True
    for online in (True, True, False, False, True):
        detector._set_online(online)
        assert detector.get_status()["online"] is online
    events = bus.query()
    assert [e["type"] for e in events] == ["stream.online", "stream.offline", "stream.online"]
    assert {e["stream_id"] for e in events} == {detector.detector_id}
    assert events[0]["data"] == {"name": "cam1"}
    bus.close()
