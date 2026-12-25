"""Camera images for ``v1.py``: MJPEG stream and single frames."""

import asyncio
import io
from typing import Any

from fastapi.responses import StreamingResponse


def video_feed(detector_manager: Any, detector_id: str) -> StreamingResponse:
    """MJPEG stream of the camera with the detection overlay."""
    return StreamingResponse(
        generate_frames(detector_manager, detector_id),
        media_type="multipart/x-mixed-replace; boundary=frame",
    )


def video_frame(detector_manager: Any, detector_id: str) -> StreamingResponse:
    """The latest processed frame as JPEG."""
    frame_bytes = detector_manager.get_frame_jpeg(detector_id)
    return StreamingResponse(content=io.BytesIO(frame_bytes), media_type="image/jpeg")


async def generate_frames(detector_manager: Any, detector_id: str):
    """Yield MJPEG parts until the client disconnects."""
    while True:
        # In a thread: drawing and encoding every frame would block the event loop
        frame_bytes = await asyncio.to_thread(detector_manager.get_live_jpeg, detector_id)
        yield (
            b"--frame\r\n"
            b"Content-Type: image/jpeg\r\n\r\n" + frame_bytes + b"\r\n"
        )
        await asyncio.sleep(0.03)
        if detector_manager.stopping:
            return
