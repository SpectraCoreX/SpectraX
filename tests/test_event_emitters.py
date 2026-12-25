"""Emit points in the CV stack: recorder (recording.completed) and detector (stream.*).

Needs the cv extra (cv2/supervision); skipped in the slim CI env.
"""

from __future__ import annotations

import sqlite3
import time

import pytest

pytest.importorskip("cv2")
pytest.importorskip("supervision")

import cv2  # noqa: E402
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
    assert [e["data"] for e in events] == [{"name": "cam1", "stream_name": "cam1"}] * 3
    bus.close()


def test_detector_detection_events_carry_stream_name(test_db_path):
    torch = pytest.importorskip("torch")
    from ultralytics.engine.results import Results

    from spectrax.detection.detector import RTSPObjectDetector

    bus = EventBus(test_db_path)
    clock = iter([0.0, 5.0])
    bus._clock = lambda: next(clock)
    detector = RTSPObjectDetector("rtsp://u:p@host:8554/video/cam1", event_bus=bus)
    detector.tracker = None
    frame = np.zeros((48, 64, 3), dtype=np.uint8)
    boxes = torch.tensor([[1.0, 2.0, 30.0, 40.0, 0.5, 0.0]])
    results = [Results(frame, path="", names={0: "person"}, boxes=boxes)]
    for _ in range(2):
        detector._process_results(frame, results)

    events = bus.query()
    assert [e["type"] for e in events] == ["detection.started", "detection.updated"]
    objects = [{"class": "person", "confidence": 0.5, "bbox": [1, 2, 30, 40]}]
    assert [e["data"] for e in events] == [{"objects": objects, "stream_name": "cam1"}] * 2
    bus.close()


def test_detection_event_subscriber_sees_the_annotated_frame(test_db_path):
    """The notifier fetches snapshot.jpg as soon as the event arrives."""
    torch = pytest.importorskip("torch")
    from ultralytics.engine.results import Results

    from spectrax.detection.detector import RTSPObjectDetector

    detector = RTSPObjectDetector("rtsp://u:p@host:8554/video/cam1")
    detector.tracker = None
    frame = np.zeros((48, 64, 3), dtype=np.uint8)
    detector.latest_frame = frame  # the frame before the detection
    seen = []

    class Bus(EventBus):
        def publish(self, type, stream_id, data):
            seen.append((detector.latest_frame.copy(), detector.detections))
            return super().publish(type, stream_id, data)

    detector.event_bus = bus = Bus(test_db_path)
    boxes = torch.tensor([[1.0, 2.0, 30.0, 40.0, 0.5, 0.0]])
    results = [Results(frame, path="", names={0: "person"}, boxes=boxes)]
    annotated, detections = detector._process_results(frame, results)

    ((seen_frame, seen_detections),) = seen
    assert annotated.any()  # the box was drawn
    assert np.array_equal(seen_frame, annotated)
    assert seen_detections == detections
    assert [d["class"] for d in detections] == ["person"]
    bus.close()


# --- detection device -------------------------------------------------------


def _stub_yolo(monkeypatch, mps, broken_device="none"):
    """Replace YOLO; return a log of (model number, device, shape) and "capture"."""
    torch = pytest.importorskip("torch")
    from spectrax.detection import detector as detector_module

    log = []
    built = []

    class Model:
        def __init__(self, _path):
            built.append(self)
            self.number = len(built)

        def __call__(self, frame, **kwargs):
            if "device" in kwargs:  # only the blank frame at load time names a device
                assert not frame.any() and kwargs["verbose"] is False
                log.append((self.number, kwargs["device"], frame.shape))
                if kwargs["device"] == broken_device:
                    raise RuntimeError("device failed")
            return []

    monkeypatch.setattr(torch.backends.mps, "is_available", lambda: mps)
    monkeypatch.setattr(detector_module, "YOLO", Model)
    monkeypatch.setattr(
        detector_module.RTSPObjectDetector, "_capture_loop", lambda self: log.append("capture")
    )
    return detector_module, log


@pytest.mark.parametrize(("mps", "device"), [(True, "mps"), (False, None)])
def test_model_is_warmed_up_on_its_device_before_capture_starts(monkeypatch, mps, device):
    detector_module, log = _stub_yolo(monkeypatch, mps)
    detector = detector_module.RTSPObjectDetector("rtsp://u:p@host/cam1")
    detector.start()
    _wait_for(lambda: "capture" in log)
    detector.stop()
    assert log == [(1, device, (540, 960, 3)), "capture"]


def test_failing_mac_gpu_falls_back_to_a_fresh_model_on_the_cpu(monkeypatch, caplog):
    detector_module, log = _stub_yolo(monkeypatch, mps=True, broken_device="mps")
    detector = detector_module.RTSPObjectDetector("rtsp://u:p@host/cam1")
    detector.load_model()
    assert [entry[:2] for entry in log] == [(1, "mps"), (2, "cpu")]
    assert detector.model.number == 2
    assert "device failed" in caplog.text


def test_failure_without_the_mac_gpu_is_raised(monkeypatch):
    detector_module, log = _stub_yolo(monkeypatch, mps=False, broken_device=None)
    detector = detector_module.RTSPObjectDetector("rtsp://u:p@host/cam1")
    with pytest.raises(RuntimeError, match="device failed"):
        detector.load_model()
    assert len(log) == 1


def test_two_cameras_share_one_loaded_model(monkeypatch):
    detector_module, log = _stub_yolo(monkeypatch, mps=True)
    manager = detector_module.DetectorManager()
    ids = [manager.add_detector(f"rtsp://u:p@host/cam{n}") for n in (1, 2)]
    first, second = (manager.get_detector(i).model for i in ids)
    manager.stop_all()
    assert first is second
    assert [entry for entry in log if entry != "capture"] == [(1, "mps", (540, 960, 3))]


# --- detection off ----------------------------------------------------------


def test_tracking_needs_detection():
    from spectrax.config import SpectraXSettings
    from spectrax.detection.config import DetectorConfig

    on, off = (
        DetectorConfig.from_settings(SpectraXSettings(detection={"enabled": enabled}))
        for enabled in (True, False)
    )
    assert (on.detect, on.tracking.enabled) == (True, True)
    assert (off.detect, off.tracking.enabled) == (False, False)


def test_camera_without_detection_shows_its_frames(test_recordings_dir, monkeypatch):
    from spectrax.detection import detector as detector_module
    from spectrax.detection.config import DetectorConfig

    class GreyCapture(_LiveCapture):
        def read(self):
            time.sleep(0.02)
            return True, np.full((48, 64, 3), 200, dtype=np.uint8)

    def no_model(_path):
        raise AssertionError("YOLO was loaded")

    monkeypatch.setattr(detector_module.cv2, "VideoCapture", GreyCapture)
    monkeypatch.setattr(detector_module, "YOLO", no_model)
    recorder = RecordingManager(recordings_dir=test_recordings_dir, codec="mp4v")
    bus = EventBus(recorder.get_database_path())
    manager = detector_module.DetectorManager(recording_manager=recorder, event_bus=bus)
    config = DetectorConfig(detect=False, resolution=(64, 48))
    camera = manager.add_detector("rtsp://u:p@host/cam1", config, enable_recording=False)
    detector = manager.get_detector(camera)
    _wait_for(lambda: detector.live_frame is not None)

    assert _decode(manager.get_frame_jpeg(camera)).min() > 190
    status = detector.get_status()
    assert (status["online"], status["model"], status["buffer_usage"]) == (True, "", 0)
    assert [(e["type"], e["stream_id"]) for e in bus.query()] == [("stream.online", camera)]
    assert recorder.frame_buffers == {}
    manager.stop_all()
    assert not _decode(detector.get_frame_jpeg()).any()  # no old picture after a stop
    bus.close()


def _decode(jpeg):
    return cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)


# --- shutdown -------------------------------------------------------------


class _RefusedCapture:
    """cv2.VideoCapture for a stream nobody serves."""

    def __init__(self, *_args):
        pass

    def set(self, *_args):
        pass

    def isOpened(self):
        return False

    def release(self):
        pass


class _LiveCapture(_RefusedCapture):
    """A camera sending frames at about 50 FPS."""

    def isOpened(self):
        return True

    def read(self):
        time.sleep(0.02)
        return True, np.zeros((48, 64, 3), dtype=np.uint8)


def _wait_for(condition):
    deadline = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.01)


def _start_manager(monkeypatch, capture, recorder=None, bus=None):
    from spectrax.detection import detector as detector_module
    from spectrax.detection.config import DetectorConfig

    monkeypatch.setattr(detector_module.cv2, "VideoCapture", capture)
    monkeypatch.setattr(detector_module, "YOLO", lambda _path: lambda *_a, **_k: [])
    # The stub model returns no results; the test triggers detections itself.
    monkeypatch.setattr(
        detector_module.RTSPObjectDetector, "_process_results", lambda self, frame, _r: (frame, [])
    )
    manager = detector_module.DetectorManager(recording_manager=recorder, event_bus=bus)
    config = DetectorConfig(reconnect_interval=30, resolution=None)
    return manager, manager.get_detector(manager.add_detector("rtsp://u:p@host/cam1", config))


def test_detector_waiting_to_reconnect_stops_at_once(monkeypatch, caplog):
    caplog.set_level("INFO")
    manager, detector = _start_manager(monkeypatch, _RefusedCapture)
    _wait_for(lambda: "Reconnecting in" in caplog.text)
    manager.begin_stop()
    detector.capture_thread.join(timeout=1.0)
    assert not detector.capture_thread.is_alive()
    manager.stop_all()
    assert "did not terminate" not in caplog.text


def test_connection_failure_is_not_reported_while_stopping(monkeypatch, caplog):
    from spectrax.detection import detector as detector_module

    monkeypatch.setattr(detector_module.cv2, "VideoCapture", _RefusedCapture)
    detector = detector_module.RTSPObjectDetector("rtsp://u:p@host/cam1")
    assert detector._connect_to_stream() is False
    assert caplog.text.count("Failed to connect") == 1
    detector.begin_stop()
    assert detector._connect_to_stream() is False
    assert caplog.text.count("Failed to connect") == 1


def test_stopping_saves_the_clip_in_progress_and_does_the_work_once(
    test_recordings_dir, monkeypatch, caplog
):
    caplog.set_level("INFO")
    recorder = RecordingManager(recordings_dir=test_recordings_dir, codec="mp4v")
    bus = EventBus(recorder.get_database_path())
    recorder.event_bus = bus
    recorder.start()
    manager, detector = _start_manager(monkeypatch, _LiveCapture, recorder, bus)
    _wait_for(lambda: detector._online)
    objects = [{"class": "person", "confidence": 0.9}]
    recorder.handle_detection(
        detector.detector_id, objects, 0.9, np.zeros((48, 64, 3), dtype=np.uint8)
    )
    (clip,) = recorder.active_recordings.values()
    _wait_for(lambda: clip["frame_count"] >= 10)

    started = time.monotonic()
    manager.begin_stop()
    manager.stop_all()
    recorder.stop()  # the lifespan stops it too
    manager.stop_all()  # and so does DetectorManager.__del__
    assert time.monotonic() - started < 1.9  # no join timed out (each is 2 s)
    assert not recorder.cleanup_thread.is_alive()

    assert caplog.text.count("Stopping recording manager") == 1
    assert caplog.text.count("All detectors stopped") == 1
    (event,) = bus.query(type="recording.completed")
    with sqlite3.connect(recorder.get_database_path()) as conn:
        ((db_id, path),) = conn.execute("SELECT id, file_path FROM recordings").fetchall()
    assert event["data"]["recording_id"] == db_id
    monkeypatch.undo()  # the real VideoCapture, to read the file
    capture = cv2.VideoCapture(path)
    assert capture.get(cv2.CAP_PROP_FRAME_COUNT) == clip["frame_count"]
    capture.release()
    bus.close()
