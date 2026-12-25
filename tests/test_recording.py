#!/usr/bin/env python3
"""
Test script for the recording functionality.
This script helps verify that the recording system is working correctly.
"""

import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from spectrax.recording import recorder as recorder_module
from spectrax.recording.recorder import RecordingManager
import numpy as np
import cv2


@pytest.fixture
def clock(monkeypatch):
    """Fake wall clock for the recorder, so timing tests need no sleeping."""
    fake = SimpleNamespace(now=1000.0)
    monkeypatch.setattr(
        recorder_module, "time", SimpleNamespace(time=lambda: fake.now, sleep=time.sleep)
    )
    return fake


def _feed(recorder, clock, start, seconds, fps=10):
    """Add frames at a steady rate; return the time the next frame is due."""
    for i in range(round(seconds * fps)):
        clock.now = start + i / fps
        recorder.add_frame("cam", np.zeros((48, 64, 3), dtype=np.uint8))
    return start + seconds


def _detect(recorder):
    frame = np.zeros((48, 64, 3), dtype=np.uint8)
    recorder.handle_detection("cam", [{"class": "person", "confidence": 0.9}], 0.9, frame)


def _finish(recorder):
    """Finalize the only clip; return (file fps, file frame count, DB duration)."""
    (recording_id,) = recorder.active_recordings
    recorder._finalize_recording(recording_id)
    path, duration = recorder.db_conn.execute(
        "SELECT file_path, duration FROM recordings"
    ).fetchone()
    recorder.stop()
    capture = cv2.VideoCapture(path)
    fps = capture.get(cv2.CAP_PROP_FPS)
    frames = capture.get(cv2.CAP_PROP_FRAME_COUNT)
    capture.release()
    return fps, frames, duration


@pytest.mark.recording
@pytest.mark.parametrize("pre_buffer", [0, 10])
@pytest.mark.parametrize("connect_delay", [4, 30])
def test_clip_timing_ignores_time_before_first_frame(
    test_recordings_dir, clock, connect_delay, pre_buffer
):
    recorder = RecordingManager(
        recordings_dir=test_recordings_dir, codec="mp4v", pre_detection_buffer=pre_buffer
    )
    recorder.register_stream("cam", "cam")

    next_frame = _feed(recorder, clock, clock.now + connect_delay, seconds=2)
    _detect(recorder)
    _feed(recorder, clock, next_frame, seconds=3)
    fps, frames, duration = _finish(recorder)

    # 3s after the detection, its own frame, and the buffered 2s before it if kept
    assert frames == 31 + (20 if pre_buffer else 0)
    assert fps == pytest.approx(10, rel=0.05)
    assert duration == pytest.approx(frames / fps, abs=0.15)


@pytest.mark.recording
def test_clip_after_an_outage_keeps_real_speed(test_recordings_dir, clock):
    recorder = RecordingManager(
        recordings_dir=test_recordings_dir, codec="mp4v", pre_detection_buffer=10
    )
    recorder.register_stream("cam", "cam")

    next_frame = _feed(recorder, clock, clock.now, seconds=2)
    _feed(recorder, clock, next_frame + 6, seconds=2)
    _detect(recorder)
    fps, frames, duration = _finish(recorder)

    assert frames == 21  # nothing from before the outage
    assert fps == pytest.approx(10, rel=0.05)
    assert duration == pytest.approx(2.1, abs=0.15)


@pytest.mark.recording
def test_pre_buffer_keeps_only_the_configured_seconds(test_recordings_dir, clock):
    recorder = RecordingManager(
        recordings_dir=test_recordings_dir, codec="mp4v", pre_detection_buffer=3
    )
    recorder.register_stream("cam", "cam")

    _feed(recorder, clock, clock.now, seconds=20)
    stats = recorder.get_recording_stats()["stream_info"]["cam"]
    recorder.stop()

    assert stats["buffer_size"] == pytest.approx(30, abs=1)
    assert stats["actual_fps"] == pytest.approx(10, rel=0.05)


@pytest.mark.recording
def test_backwards_clock_step_does_not_grow_the_buffer(test_recordings_dir, clock):
    recorder = RecordingManager(
        recordings_dir=test_recordings_dir, codec="mp4v", pre_detection_buffer=3
    )
    recorder.register_stream("cam", "cam")

    next_frame = _feed(recorder, clock, clock.now, seconds=5)
    _feed(recorder, clock, next_frame - 600, seconds=20)
    stats = recorder.get_recording_stats()["stream_info"]["cam"]
    recorder.stop()

    assert stats["buffer_size"] == pytest.approx(30, abs=1)
    assert stats["actual_fps"] == pytest.approx(10, rel=0.05)

@pytest.mark.recording
def test_repeated_timestamp_does_not_grow_the_buffer(test_recordings_dir):
    recorder = RecordingManager(recordings_dir=test_recordings_dir, codec="mp4v")
    recorder.register_stream("cam", "cam")

    for _ in range(50):
        recorder.add_frame("cam", np.zeros((48, 64, 3), dtype=np.uint8), timestamp=5.0)
    stats = recorder.get_recording_stats()["stream_info"]["cam"]
    recorder.stop()

    assert stats["buffer_size"] == 1


def create_test_frame(width=640, height=480, text="Test Frame", frame_num=0):
    """Create a test frame with some text."""
    frame = np.zeros((height, width, 3), dtype=np.uint8)
    
    # Add some color gradient
    for i in range(height):
        frame[i, :, 0] = int(255 * i / height)  # Blue gradient
        frame[i, :, 1] = int(128 * (1 - i / height))  # Green gradient
    
    # Add text
    cv2.putText(frame, f"{text} #{frame_num}", (50, height//2), 
                cv2.FONT_HERSHEY_SIMPLEX, 1, (255, 255, 255), 2)
    
    # Add timestamp
    timestamp = time.strftime("%H:%M:%S")
    cv2.putText(frame, timestamp, (50, height - 50), 
                cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2)
    
    return frame

def test_recording_system(filter_objects=False):
    """Test the recording system with simulated frames and detections."""
    print("🧪 Testing Recording System")
    print("=" * 50)
    
    # Initialize recording manager
    recordings_dir = Path.home() / "test-recordings"
    print(f"📁 Using recordings directory: {recordings_dir}")
    
    # Set up object filtering if requested
    record_objects = []
    if filter_objects:
        record_objects = ["person", "car"]
        print(f"🔍 Filtering recordings to only include: {', '.join(record_objects)}")
    
    recorder = RecordingManager(
        recordings_dir=str(recordings_dir),
        pre_detection_buffer=5,  # 5 seconds for faster testing
        post_detection_buffer=5,
        min_confidence=0.3,
        target_fps=10,  # Lower FPS for testing
        record_objects=record_objects
    )
    
    try:
        # Start the recording manager
        recorder.start()
        print("✅ Recording manager started")
        
        # Register a test stream
        stream_id = "test-stream-001"
        stream_name = "Test Camera"
        recorder.register_stream(stream_id, stream_name)
        print(f"✅ Registered stream: {stream_name}")
        
        # Simulate adding frames to build up the buffer
        print("📹 Adding frames to buffer...")
        for i in range(60):  # 6 seconds of frames at 10 FPS
            frame = create_test_frame(text="Pre-Detection", frame_num=i)
            recorder.add_frame(stream_id, frame)
            time.sleep(0.1)  # 10 FPS
            
            if i % 10 == 0:
                print(f"  Added {i+1} frames...")
        
        print("✅ Buffer filled with pre-detection frames")
        
        # Simulate a detection event
        print("🎯 Simulating object detection...")
        detection_frame = create_test_frame(text="DETECTION!", frame_num=61)
        
        # Create mock detection objects
        mock_objects = [
            {
                "class": "person",
                "confidence": 0.85,
                "bbox": [100, 100, 200, 300]
            },
            {
                "class": "car", 
                "confidence": 0.72,
                "bbox": [300, 150, 500, 350]
            }
        ]
        
        # Trigger recording
        recorder.handle_detection(stream_id, mock_objects, 0.85, detection_frame)
        print("✅ Detection event triggered")
        
        # Continue adding frames during detection
        print("📹 Adding frames during detection period...")
        for i in range(30):  # 3 seconds of detection frames
            frame = create_test_frame(text="DURING DETECTION", frame_num=62+i)
            recorder.add_frame(stream_id, frame)
            time.sleep(0.1)
        
        # Add post-detection frames
        print("📹 Adding post-detection frames...")
        for i in range(50):  # 5 seconds of post-detection frames
            frame = create_test_frame(text="Post-Detection", frame_num=92+i)
            recorder.add_frame(stream_id, frame)
            time.sleep(0.1)
        
        print("✅ Recording should be complete")
        
        # Wait a bit for recording to finalize
        print("⏳ Waiting for recording to finalize...")
        time.sleep(8)  # Wait longer than post_detection_buffer
        
        # Check if recording was created
        recording_files = list(recordings_dir.glob("*.mp4"))
        if recording_files:
            print(f"✅ Recording created: {recording_files[0]}")
            print(f"📊 File size: {recording_files[0].stat().st_size} bytes")
            
            # Check for thumbnail
            thumbnail_files = list(recordings_dir.glob("*_thumb.jpg"))
            if thumbnail_files:
                print(f"✅ Thumbnail created: {thumbnail_files[0]}")
            else:
                print("⚠️  No thumbnail found")
        else:
            print("❌ No recording file found!")
        
        # Get recording stats
        stats = recorder.get_recording_stats()
        print(f"📈 Recording stats: {stats}")
        
    except Exception as e:
        print(f"❌ Error during test: {e}")
        import traceback
        traceback.print_exc()
    finally:
        # Clean up
        recorder.stop()
        print("🛑 Recording manager stopped")

def test_with_object_filtering():
    """Test recording with object filtering."""
    print("\n\n🧪 Testing Recording System WITH Object Filtering")
    print("=" * 50)
    
    # Test with object filtering
    test_recording_system(filter_objects=True)

if __name__ == "__main__":
    import sys
    
    if len(sys.argv) > 1 and sys.argv[1] == "--filter":
        # Test with object filtering
        test_with_object_filtering()
    elif len(sys.argv) > 1 and sys.argv[1] == "--all":
        # Test both modes
        test_recording_system(filter_objects=False)
        test_with_object_filtering()
    else:
        # Default: test without filtering
        test_recording_system(filter_objects=False)
