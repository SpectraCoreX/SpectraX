"""Recording handlers, registered by ``v1.py``."""

import logging
from typing import Any, Optional

from fastapi import Depends, HTTPException, Query

from spectrax.api.deps import get_recordings_api
from spectrax.auth_gate import AuthPrincipal, require_admin, require_read

logger = logging.getLogger(__name__)


async def get_recordings(
    stream_id: Optional[str] = None,
    stream_name: Optional[str] = None,
    limit: int = Query(100, gt=0, le=1000),
    offset: int = Query(0, ge=0),
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    object_type: Optional[str] = None,
    min_confidence: Optional[float] = None,
    sort_by: str = Query("timestamp", regex=r"^(timestamp|confidence|duration)$"),
    sort_order: str = Query("desc", regex=r"^(asc|desc)$"),
    recordings_api: Any = Depends(get_recordings_api),
    _principal: AuthPrincipal = Depends(require_read),
):
    """Get list of recordings from the database with filtering and sorting options."""
    try:
        recordings = recordings_api.get_recordings(
            stream_id=stream_id,
            stream_name=stream_name,
            limit=limit,
            offset=offset,
            start_date=start_date,
            end_date=end_date,
            object_type=object_type,
            min_confidence=min_confidence,
            sort_by=sort_by,
            sort_order=sort_order,
        )
        total = recordings_api.get_recordings_count(
            stream_id=stream_id,
            stream_name=stream_name,
            start_date=start_date,
            end_date=end_date,
            object_type=object_type,
            min_confidence=min_confidence,
        )
        return {
            "total": total,
            "offset": offset,
            "limit": limit,
            "recordings": recordings,
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error retrieving recordings: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail="Internal server error") from e


async def get_recording_stats(
    stream_id: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    recordings_api: Any = Depends(get_recordings_api),
    _principal: AuthPrincipal = Depends(require_read),
):
    """Get comprehensive statistics about recordings."""
    try:
        return recordings_api.get_comprehensive_stats(
            stream_id=stream_id,
            start_date=start_date,
            end_date=end_date,
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error retrieving recording statistics: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail="Internal server error") from e


async def delete_recording(
    recording_id: int,
    recordings_api: Any = Depends(get_recordings_api),
    _principal: AuthPrincipal = Depends(require_admin),
):
    """Delete a recording by ID. Requires admin scope."""
    try:
        success = recordings_api.delete_recording(recording_id)
        if not success:
            raise HTTPException(
                status_code=404, detail=f"Recording {recording_id} not found"
            )
        return {"success": True, "message": f"Recording {recording_id} deleted"}
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error deleting recording %s: %s", recording_id, e, exc_info=True)
        raise HTTPException(status_code=500, detail="Internal server error") from e


async def get_recording_detail(
    recording_id: int,
    recordings_api: Any = Depends(get_recordings_api),
    _principal: AuthPrincipal = Depends(require_read),
):
    """Get detailed information about a specific recording."""
    try:
        recording = recordings_api.get_recording_by_id(recording_id)
        if not recording:
            raise HTTPException(
                status_code=404, detail=f"Recording {recording_id} not found"
            )
        return recording
    except HTTPException:
        raise
    except Exception as e:
        logger.error(
            "Error retrieving recording %s: %s", recording_id, e, exc_info=True
        )
        raise HTTPException(status_code=500, detail="Internal server error") from e
