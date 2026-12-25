"""Object detection and video processing for video-feed."""

import cv2
import numpy as np
import time
import os
from typing import Dict, List, Tuple, Optional, Union, Any
from pathlib import Path
import threading
import queue
import torch
from ultralytics import YOLO
import supervision as sv
import logging
from concurrent.futures import ThreadPoolExecutor
import uuid

from spectrax.config import mask_camera
from spectrax.recording.recorder import RecordingManager
from spectrax.detection.config import DetectorConfig
from spectrax.utils import resolve_model_path

# Configure logging
logging.basicConfig(level=logging.INFO, 
                    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger('video-detector')

OVERLAY_MAX_AGE_SECONDS = 2.0  # The live view shows no boxes older than this
# Cameras on Wi-Fi send several frames at once and then none for a while (measured: 6 frames
# every 180 ms). The live view runs this much late to show them at an even speed.
LIVE_DELAY_SECONDS = 0.5

class RTSPObjectDetector:
    """Process RTSP stream with YOLO object detection."""
    
    def __init__(
        self,
        source_url: str,
        config: Optional[DetectorConfig] = None,
        recording_manager: Optional[RecordingManager] = None,
        event_bus: Optional[Any] = None
    ):
        """Initialize the RTSP object detector.
        
        Args:
            source_url: RTSP source URL with credentials
            config: DetectorConfig instance (uses defaults if None)
            recording_manager: Optional recording manager for event-based recording
            event_bus: Optional spectrax.events.EventBus for stream/detection events
        """
        self.source_url = source_url
        self.config = config or DetectorConfig()
        
        # Extract config values for convenience
        self.model_path = resolve_model_path(self.config.model_path)
        self.confidence = self.config.confidence
        self.buffer_size = self.config.buffer_size
        self.reconnect_interval = self.config.reconnect_interval
        self.resolution = self.config.resolution
        
        # Initialize components
        self.model = None
        self.cap = None
        self.frame_buffer = queue.Queue(maxsize=self.buffer_size)
        self.live_frames = ()  # (when to show it, camera frame), oldest first; never modified
        self.latest_frame = None  # newest processed frame, with its boxes
        self.overlays = ()  # (when its frame is shown, detections, labels), oldest first
        self._stream_offset = None  # time.monotonic() minus stream time, without network delay
        self.running = False
        self._stop_event = threading.Event()  # wakes the capture loop from its waits
        self.processing_thread = None
        self.capture_thread = None
        
        # Stats
        self.fps = 0
        self.frame_count = 0
        self.last_fps_update = 0
        self.detections = []
        
        # Supervision annotators from config
        self.box_annotator = self.config.create_box_annotator()
        self.label_annotator = self.config.create_label_annotator()
        
        # Tracking
        self.tracker = self.config.create_tracker()  # ByteTrack tracker (None if disabled)
        
        # Recording
        self.recording_manager = recording_manager
        self.detector_id = str(uuid.uuid4())  # Unique ID for this detector instance
        
        # Events
        self.event_bus = event_bus
        self._online = False
        
    def load_model(self) -> None:
        """Load YOLO model and run it once, which fixes the device for later calls."""
        blank = self._blank_frame()
        # None lets ultralytics choose: CUDA, else CPU. It never chooses the Mac GPU itself.
        device = "mps" if torch.backends.mps.is_available() else None
        try:
            logger.info(f"Loading model {self.model_path}")
            model = YOLO(self.model_path)
            try:
                model(blank, verbose=False, device=device)
            except Exception:
                if device is None:
                    raise
                logger.exception("Detection failed on the Mac GPU, using the CPU")
                device = "cpu"
                model = YOLO(self.model_path)
                model(blank, verbose=False, device=device)
            self.model = model
            device = device or ("cuda" if torch.cuda.is_available() else "cpu")
            logger.info(f"Detection runs on {device}")
        except Exception as e:
            logger.error(f"Failed to load model: {e}")
            raise
            
    def start(self) -> None:
        """Start capture and processing threads."""
        if self.running:
            return
            
        if self.config.detect and self.model is None:
            self.load_model()
            
        self.running = True
        self._stop_event.clear()
        self.capture_thread = threading.Thread(target=self._capture_loop)
        self.capture_thread.daemon = True
        self.capture_thread.start()
        
        if self.config.detect:
            self.processing_thread = threading.Thread(target=self._processing_loop)
            self.processing_thread.daemon = True
            self.processing_thread.start()
        
        # Register with recording manager if available
        if self.recording_manager:
            stream_name = self.get_name()
            self.recording_manager.register_stream(self.detector_id, stream_name)
            
        # Silent - shown in main status
        # logger.info("Detector started")
        
    def begin_stop(self) -> None:
        """Tell the threads to stop, without waiting for them."""
        self.running = False
        self._stop_event.set()
        
    def stop(self) -> None:
        """Stop all processing threads."""
        logger.info("Stopping detector thread operations...")
        
        self.begin_stop()
        self._set_online(False)
        
        # Unregister from recording manager if available
        if self.recording_manager:
            self.recording_manager.unregister_stream(self.detector_id)
        
        # Clear the buffer to unblock any waiting threads
        try:
            while not self.frame_buffer.empty():
                self.frame_buffer.get_nowait()
        except Exception:
            pass
            
        # Wait for threads to terminate
        if self.capture_thread and self.capture_thread.is_alive():
            logger.info("Waiting for capture thread to terminate...")
            self.capture_thread.join(timeout=2.0)
            if self.capture_thread.is_alive():
                logger.warning("Capture thread did not terminate gracefully")
            
        if self.processing_thread and self.processing_thread.is_alive():
            logger.info("Waiting for processing thread to terminate...")
            self.processing_thread.join(timeout=2.0)
            if self.processing_thread.is_alive():
                logger.warning("Processing thread did not terminate gracefully")
            
        # Release the capture device
        if self.cap:
            logger.info("Releasing capture device...")
            self.cap.release()
            self.cap = None
            
        # Reset state
        self.live_frames = ()
        self.latest_frame = None
        self.overlays = ()
        self.detections = []
        self.fps = 0
        self.frame_count = 0
        
        # Reset tracker if it exists
        if self.tracker is not None:
            self.tracker.reset()
            
        logger.info("Detector stopped successfully")
        
    def _connect_to_stream(self) -> bool:
        """Connect to RTSP/RTSPS stream."""
        if self.cap is not None:
            self.cap.release()
            
        # Mask credentials in log message for security
        log_url = self._mask_credentials(self.source_url)
        # Silent - connection status shown in main display
        # logger.info(f"Connecting to stream: {log_url}")
        
        # Set transport protocol options for RTSP/RTSPS
        # Use TCP as transport to avoid packet loss
        os_path = f"{self.source_url}"
        
        # Configure OpenCV to use FFMPEG backend with specific settings for RTSPS
        self.cap = cv2.VideoCapture(os_path, cv2.CAP_FFMPEG)
        
        # Additional options for RTSP/RTSPS streams
        self.cap.set(cv2.CAP_PROP_BUFFERSIZE, 2)  # Smaller buffer for lower latency
        
        # Check if connection was successful
        if not self.cap.isOpened():
            # MediaMTX gets the same Ctrl+C and may already be gone
            if not self._stop_event.is_set():
                logger.error("Failed to connect to stream. Check URL and credentials.")
            return False
        
        # Silent - connection status shown in main display
        # logger.info("Connected to stream successfully")
        return True
        
    def _mask_credentials(self, url: str) -> str:
        """Mask credentials in a source URL for logs and API responses."""
        scheme, is_url, rest = url.partition("://")
        if not is_url:
            return mask_camera(url)
        authority, slash, path = rest.partition("/")
        _, has_login, host = authority.rpartition("@")
        if has_login:
            host = f"***:***@{host}"
        elif "@" in path:
            host = "***"  # an unescaped / in the password split it
        return f"{scheme}://{host}{slash}{mask_camera(path) if path else ''}"
    
    def _resize_with_aspect_ratio(self, frame: np.ndarray, target_size: Tuple[int, int]) -> np.ndarray:
        """Resize frame while maintaining aspect ratio.
        
        Args:
            frame: Input frame
            target_size: Target (width, height)
        
        Returns:
            Resized frame with aspect ratio maintained
        """
        target_width, target_height = target_size
        height, width = frame.shape[:2]
        
        # Calculate aspect ratios
        frame_aspect = width / height
        target_aspect = target_width / target_height
        
        # Determine scaling to fit within target size while maintaining aspect ratio
        if frame_aspect > target_aspect:
            # Frame is wider - fit to width
            new_width = target_width
            new_height = int(target_width / frame_aspect)
        else:
            # Frame is taller - fit to height
            new_height = target_height
            new_width = int(target_height * frame_aspect)
        
        # Resize frame
        resized = cv2.resize(frame, (new_width, new_height))
        
        # Create canvas with target size and black background
        canvas = np.zeros((target_height, target_width, 3), dtype=np.uint8)
        
        # Calculate position to center the resized frame
        y_offset = (target_height - new_height) // 2
        x_offset = (target_width - new_width) // 2
        
        # Place resized frame on canvas
        canvas[y_offset:y_offset + new_height, x_offset:x_offset + new_width] = resized
        
        return canvas
        
    def _capture_loop(self) -> None:
        """Main capture loop to read frames from RTSP."""
        while self.running:
            if self.cap is None or not self.cap.isOpened():
                if not self._connect_to_stream():
                    self._set_online(False)
                    if self.running:
                        logger.info(f"Reconnecting in {self.reconnect_interval} seconds...")
                    self._stop_event.wait(self.reconnect_interval)
                    continue
            
            ret, frame = self.cap.read()
            if not ret:
                self._set_online(False)
                if self.running:
                    logger.warning("Failed to read frame, reconnecting...")
                if not self._stop_event.wait(1):
                    self._connect_to_stream()
                continue
            # Time in the stream: frames arrive in bursts, for example on connect
            position = self.cap.get(cv2.CAP_PROP_POS_MSEC) / 1000
            self._set_online(True)
                
            # Resize frame if needed (maintaining aspect ratio)
            if self.resolution:
                frame = self._resize_with_aspect_ratio(frame, self.resolution)
            show_at = self._show_at(position)
            now = time.monotonic()
            # Keep the frame on screen and those still to be shown
            shown = [item for item in self.live_frames if item[0] <= now][-1:]
            waiting = [item for item in self.live_frames if item[0] > now]
            self.live_frames = (*shown, *waiting, (show_at, frame))
                
            # Update FPS counter
            current_time = time.time()
            if current_time - self.last_fps_update >= 1.0:
                self.fps = self.frame_count
                self.frame_count = 0
                self.last_fps_update = current_time
            self.frame_count += 1
            
            # Send frame to recording manager buffer if available
            if self.recording_manager and frame is not None:
                self.recording_manager.add_frame(
                    self.detector_id, frame.copy(), position if position > 0 else None
                )
            
            if not self.config.detect:
                continue
            
            # Add to buffer, drop the oldest frame if buffer is full
            if self.frame_buffer.full():
                try:
                    self.frame_buffer.get_nowait()
                except queue.Empty:
                    pass  # the processing thread took it
            self.frame_buffer.put_nowait((show_at, frame))  # only this thread adds frames
                
    def _show_at(self, position: float) -> float:
        """Return the time.monotonic() at which the live view shows a frame.
        
        Args:
            position: Stream time of the frame in seconds, 0 or less if unknown
        """
        now = time.monotonic()
        if position <= 0:
            return now
        # The frame with the least delay so far gives the offset. It rises slowly, to follow a
        # camera clock that runs slower than ours, and starts over when the stream time does.
        offset = now - position
        if self._stream_offset is not None and offset - self._stream_offset < 2.0:
            offset = min(offset, self._stream_offset + 0.0001)
        self._stream_offset = offset
        return position + offset + LIVE_DELAY_SECONDS
        
    def _processing_loop(self) -> None:
        """Process frames with object detection."""
        while self.running:
            try:
                # Skip frames too old to have their boxes ready when the live view shows them
                show_at, frame = self.frame_buffer.get(timeout=1.0)
                while (
                    not self.frame_buffer.empty()
                    and time.monotonic() > show_at - LIVE_DELAY_SECONDS / 2
                ):
                    show_at, frame = self.frame_buffer.get_nowait()
                
                # Run YOLO detection
                results = self.model(frame, conf=self.confidence, verbose=False)
                
                # Process results
                self._process_results(frame, results, show_at)
                
            except queue.Empty:
                # No frames in the buffer
                continue
            except Exception as e:
                logger.error(f"Error processing frame: {e}")
                time.sleep(0.1)
                
    def _process_results(self, frame: np.ndarray, results, show_at: float):
        """Process YOLO results using Supervision and annotate frame."""
        # Extract the first result (only one image processed at a time)
        result = results[0]
        
        # Convert YOLO results to Supervision Detections format
        detections_sv = sv.Detections.from_ultralytics(result)
        
        # Apply filters using Supervision's native capabilities
        detections_sv = self._apply_filters(detections_sv, result.names)
        
        # Apply tracking if enabled
        if self.tracker is not None:
            detections_sv = self.tracker.update_with_detections(detections_sv)
        
        # Build labels for each detection
        labels = self._build_labels(detections_sv, result.names)
        
        annotated_frame = self._annotate(frame, detections_sv, labels)
        
        # Convert to legacy format for backward compatibility with recording manager
        detections_list = self._sv_to_legacy_format(detections_sv, result.names)
        
        # Store before publishing: subscribers fetch the snapshot on the event
        self.latest_frame = annotated_frame
        recent = [item for item in self.overlays if show_at - item[0] <= OVERLAY_MAX_AGE_SECONDS]
        self.overlays = (*recent, (show_at, detections_sv, labels))
        self.detections = detections_list
        
        # Calculate max confidence for recording trigger
        max_conf = float(detections_sv.confidence.max()) if len(detections_sv) > 0 else 0
        
        # Trigger recording if we have detections and a recording manager
        if detections_list and self.recording_manager and max_conf > 0:
            self.recording_manager.handle_detection(
                self.detector_id, 
                detections_list, 
                max_conf, 
                annotated_frame.copy()
            )
        
        # Throttled detection.started / detection.updated (see EventBus.detection)
        if detections_list and self.event_bus:
            self.event_bus.detection(self.detector_id, detections_list, self.get_name())
        
        return annotated_frame, detections_list
    
    def _annotate(self, frame: np.ndarray, detections: sv.Detections, labels: list[str]) -> np.ndarray:
        """Return a copy of the frame with boxes, labels and the camera FPS drawn on it."""
        annotated_frame = self.box_annotator.annotate(
            scene=frame.copy(),
            detections=detections
        )
        annotated_frame = self.label_annotator.annotate(
            scene=annotated_frame,
            detections=detections,
            labels=labels
        )

        # Add FPS overlay
        fps_text = f"FPS: {self.fps}"
        cv2.putText(annotated_frame, fps_text, (10, 30), 
                    cv2.FONT_HERSHEY_SIMPLEX, 1, (0, 255, 255), 2)
        return annotated_frame

    def _build_labels(self, detections: sv.Detections, class_names: Dict) -> List[str]:
        """Build label strings for detections, including tracker IDs if available.
        
        Args:
            detections: Supervision Detections object
            class_names: Dictionary mapping class IDs to names
        
        Returns:
            List of label strings
        """
        labels = []
        for i in range(len(detections)):
            class_name = class_names[detections.class_id[i]]
            confidence = detections.confidence[i]
            
            # Include tracker ID if tracking is enabled and available
            if self.tracker is not None and detections.tracker_id is not None:
                tracker_id = detections.tracker_id[i]
                label = f"{class_name} #{tracker_id} {confidence:.2f}"
            else:
                label = f"{class_name} {confidence:.2f}"
            
            labels.append(label)
        
        return labels
    
    def _apply_filters(self, detections: sv.Detections, class_names: Dict) -> sv.Detections:
        """Apply configured filters to detections using Supervision's native filtering.
        
        Args:
            detections: Supervision Detections object
            class_names: Dictionary mapping class IDs to names
        
        Returns:
            Filtered Detections object
        """
        if len(detections) == 0:
            return detections
        
        # Filter by class if specified in config
        if self.config.filter_classes:
            # Get class IDs for the specified class names
            allowed_class_ids = [
                class_id for class_id, name in class_names.items() 
                if name in self.config.filter_classes
            ]
            if allowed_class_ids:
                detections = detections[np.isin(detections.class_id, allowed_class_ids)]
        
        # Filter by minimum area if specified
        if self.config.min_detection_area is not None:
            detections = detections[detections.area > self.config.min_detection_area]
        
        # Filter by maximum area if specified
        if self.config.max_detection_area is not None:
            detections = detections[detections.area < self.config.max_detection_area]
        
        return detections
    
    def _sv_to_legacy_format(self, detections_sv: sv.Detections, class_names: Dict) -> List[Dict]:
        """Convert Supervision Detections to legacy format for backward compatibility.
        
        Args:
            detections_sv: Supervision Detections object
            class_names: Dictionary mapping class IDs to names
        
        Returns:
            List of detection dictionaries in legacy format
        """
        detections = []
        for i in range(len(detections_sv)):
            x1, y1, x2, y2 = detections_sv.xyxy[i]
            detection = {
                "class": class_names[detections_sv.class_id[i]],
                "confidence": float(detections_sv.confidence[i]),
                "bbox": [int(x1), int(y1), int(x2), int(y2)]
            }
            
            # Add tracker_id if tracking is enabled and available
            if self.tracker is not None and detections_sv.tracker_id is not None:
                detection["tracker_id"] = int(detections_sv.tracker_id[i])
            
            detections.append(detection)
        return detections
        
    def _set_online(self, online: bool) -> None:
        """Publish stream.online / stream.offline when frame flow starts or stops."""
        if online == self._online or (online and not self.running):
            return
        self._online = online
        self.overlays = ()  # boxes from before an outage are out of date
        if self.event_bus:
            try:
                self.event_bus.publish(
                    "stream.online" if online else "stream.offline",
                    self.detector_id,
                    {"name": self.get_name(), "stream_name": self.get_name()},
                )
            except Exception:
                # Never let an event-log failure kill the capture thread.
                logger.exception("Failed to publish stream event")
    
    def get_frame_jpeg(self) -> bytes:
        """Get the latest processed frame, else the newest camera frame, as JPEG bytes."""
        frame, live_frames = self.latest_frame, self.live_frames
        if frame is None and live_frames:
            frame = live_frames[-1][1]
        return self._encode_jpeg(frame)
        
    def get_live_jpeg(self) -> bytes:
        """Get the camera frame to show now, with its boxes, as JPEG bytes."""
        # Read once: the capture and processing threads replace both at any time
        live_frames, overlays = self.live_frames, self.overlays
        if not live_frames:
            return self._encode_jpeg(None)
        now = time.monotonic()
        show_at, frame = next(
            (item for item in reversed(live_frames) if item[0] <= now), live_frames[0]
        )
        overlay = next((item for item in reversed(overlays) if item[0] <= show_at), None)
        if overlay is not None and show_at - overlay[0] <= OVERLAY_MAX_AGE_SECONDS:
            frame = self._annotate(frame, *overlay[1:])
        return self._encode_jpeg(frame)
        
    def _encode_jpeg(self, frame: np.ndarray | None) -> bytes:
        """Encode a frame, or a blank one for None."""
        _, buffer = cv2.imencode('.jpg', self._blank_frame() if frame is None else frame)
        return buffer.tobytes()
        
    def _blank_frame(self) -> np.ndarray:
        """Black frame in the configured resolution."""
        width, height = self.resolution or (640, 640)
        return np.zeros((height, width, 3), dtype=np.uint8)
        
    def get_status(self) -> Dict:
        """Get detector status information."""
        return {
            "running": self.running,
            "online": self._online,
            "fps": self.fps,
            "source": self._mask_credentials(self.source_url),
            "model": self.model_path if self.config.detect else "",
            "resolution": self.resolution,
            "detections": len(self.detections),
            "buffer_usage": self.frame_buffer.qsize() / self.buffer_size,
            "tracking_enabled": self.tracker is not None
        }
        
    def get_name(self) -> str:
        """Get a human-friendly name for this detector."""
        if '@' in self.source_url:
            # Extract path from URL (after credentials and host)
            path = self.source_url.split('@')[-1].split('/')[-1]
            return path
        return "camera"
        

class DetectorManager:
    """Manage multiple object detectors."""
    
    def __init__(
        self,
        recording_manager: Optional[RecordingManager] = None,
        event_bus: Optional[Any] = None,
    ):
        """Initialize the detector manager."""
        self.detectors = {}
        self.event_bus = event_bus
        self.default_detector_id = None
        self.model_cache = {}
        self.stopping = False  # live view streams end when this is set
        self._stopped = False
        self.recording_manager = recording_manager
        # Use a thread pool for sharing across detectors
        self.executor = ThreadPoolExecutor(max_workers=3)
        self._lock = threading.RLock()
        
    def add_detector(self, 
                    source_url: str, 
                    config: Optional[DetectorConfig] = None,
                    enable_recording: bool = True) -> str:
        """Add a new detector for a stream.
        
        Args:
            source_url: RTSP source URL with credentials
            config: DetectorConfig instance (uses defaults if None)
            enable_recording: Whether to enable recording for this detector
        
        Returns:
            Detector ID (UUID)
        """
        detector_id = str(uuid.uuid4())
        
        # Use default config if not provided
        if config is None:
            config = DetectorConfig()
        
        with self._lock:
            detector = RTSPObjectDetector(
                source_url=source_url,
                config=config,
                recording_manager=self.recording_manager if enable_recording else None,
                event_bus=self.event_bus,
            )
            # One id for the API, recordings and events (start() registers it with the recorder)
            detector.detector_id = detector_id
            
            # Reuse model if already loaded
            if config.detect:
                if detector.model_path not in self.model_cache:
                    detector.load_model()
                    self.model_cache[detector.model_path] = detector.model
                detector.model = self.model_cache[detector.model_path]
            
            detector.start()
            self.detectors[detector_id] = detector
            
            # Set as default if it's the first one
            if self.default_detector_id is None:
                self.default_detector_id = detector_id
                
        # Silent - shown in main status
        # logger.info(f"Added detector {detector_id} for stream {detector.get_name()}")
        return detector_id
    
    def remove_detector(self, detector_id: str) -> bool:
        """Remove a detector by ID.
        
        Args:
            detector_id: ID of the detector to remove
        
        Returns:
            True if detector was removed, False if not found
        """
        with self._lock:
            if detector_id not in self.detectors:
                return False
                
            detector = self.detectors[detector_id]
            detector.stop()
            del self.detectors[detector_id]
            
            # Update default if needed
            if detector_id == self.default_detector_id:
                if self.detectors:
                    self.default_detector_id = next(iter(self.detectors.keys()))
                else:
                    self.default_detector_id = None
                    
        logger.info(f"Removed detector {detector_id}")
        return True
    
    def get_detector(self, detector_id: Optional[str] = None) -> Optional[RTSPObjectDetector]:
        """Get a detector by ID or the default detector.
        
        Args:
            detector_id: ID of the detector to get, or None for default
        
        Returns:
            The detector or None if not found
        """
        with self._lock:
            if detector_id is None:
                if self.default_detector_id is None:
                    return None
                return self.detectors.get(self.default_detector_id)
            return self.detectors.get(detector_id)
    
    def get_all_detectors(self) -> Dict[str, RTSPObjectDetector]:
        """Get all detectors.
        
        Returns:
            Dictionary of detector_id -> detector
        """
        with self._lock:
            return dict(self.detectors)
    
    def get_detector_status(self, detector_id: Optional[str] = None) -> Dict:
        """Get status information for a detector or all detectors."""
        if detector_id is not None:
            detector = self.get_detector(detector_id)
            if detector is None:
                return {"error": "Detector not found"}
            return detector.get_status()
        
        # Return status of all detectors
        result = {}
        for det_id, detector in self.get_all_detectors().items():
            result[det_id] = {
                "name": detector.get_name(),
                **detector.get_status()
            }
        return result
        
    def get_frame_jpeg(self, detector_id: Optional[str] = None) -> bytes:
        """Get the latest processed frame from a detector."""
        detector = self.get_detector(detector_id)
        return self._no_detector_jpeg() if detector is None else detector.get_frame_jpeg()
    
    def get_live_jpeg(self, detector_id: str | None = None) -> bytes:
        """Get the camera frame to show now, with its boxes, from a detector."""
        detector = self.get_detector(detector_id)
        return self._no_detector_jpeg() if detector is None else detector.get_live_jpeg()

    def _no_detector_jpeg(self) -> bytes:
        """Blank frame with "No active detector"."""
        blank = np.zeros((480, 640, 3), dtype=np.uint8)
        cv2.putText(blank, "No active detector", (100, 240),
                   cv2.FONT_HERSHEY_SIMPLEX, 1, (255, 255, 255), 2)
        _, buffer = cv2.imencode('.jpg', blank)
        return buffer.tobytes()
    
    def begin_stop(self) -> None:
        """End live view streams and tell detectors to stop, without waiting for them."""
        self.stopping = True
        for detector in list(self.detectors.values()):
            detector.begin_stop()
            
    def stop_all(self):
        """Stop all detectors. Safe to call again: ``__del__`` does."""
        if self._stopped:
            return
        self._stopped = True
        self.begin_stop()
        logger.info(f"Stopping {len(self.detectors)} detectors")
        with self._lock:
            for detector_id, detector in list(self.detectors.items()):
                logger.info(f"Stopping detector {detector_id}")
                try:
                    detector.stop()
                except Exception as e:
                    logger.error(f"Error stopping detector {detector_id}: {e}")
            self.detectors.clear()
            self.default_detector_id = None
        
        # Shutdown thread pool
        self.executor.shutdown(wait=True)
        
        # Stop recording manager if available
        if self.recording_manager:
            self.recording_manager.stop()
            
        logger.info("All detectors stopped")
    
    def __del__(self):
        """Clean up resources."""
        self.stop_all()
