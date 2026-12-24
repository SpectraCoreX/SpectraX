"""Statistics handlers, registered by ``v1.py``."""

import logging
import sqlite3
from typing import Any, Optional

from fastapi import Depends, HTTPException, Query

from spectrax.api.deps import get_recordings_api
from spectrax.auth_gate import AuthPrincipal, require_read

logger = logging.getLogger(__name__)


async def get_object_stats(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    stream_id: Optional[str] = None,
    recordings_api: Any = Depends(get_recordings_api),
    _principal: AuthPrincipal = Depends(require_read),
):
    """Get statistics about detected objects over time."""
    try:
        stats = recordings_api.get_object_stats(
            start_date=start_date,
            end_date=end_date,
            stream_id=stream_id,
        )
        return {"stats": stats}
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error retrieving object statistics: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail="Internal server error") from e


async def get_time_stats(
    object_type: Optional[str] = None,
    days: int = Query(7, gt=0, le=90),
    stream_id: Optional[str] = None,
    recordings_api: Any = Depends(get_recordings_api),
    _principal: AuthPrincipal = Depends(require_read),
):
    """Get detection statistics by time of day."""
    try:
        stats = recordings_api.get_time_stats(
            object_type=object_type,
            days=days,
            stream_id=stream_id,
        )
        return {"stats": stats}
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error retrieving time statistics: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail="Internal server error") from e


def _recording_stats(recordings_api: Any, stream_id: str) -> Optional[dict]:
    """Stats of one stream, or None without a working DB, which must not hide live streams."""
    try:
        return recordings_api.get_stream_stats(stream_id) if recordings_api else None
    except sqlite3.Error:
        return None  # already logged by RecordingsAPI


def stream_statuses(detector_manager: Any, recordings_api: Any) -> dict[str, dict]:
    """Detector status per stream id, plus recording stats when the DB works."""
    return {
        stream_id: {
            **status,
            "recording_stats": _recording_stats(recordings_api, stream_id),
        }
        for stream_id, status in detector_manager.get_detector_status().items()
    }
