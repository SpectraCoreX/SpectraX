"""Serves files from the recordings directory, with security checks. Used by ``v1.py``."""

import logging
from pathlib import Path

from fastapi import HTTPException
from fastapi.responses import FileResponse

logger = logging.getLogger(__name__)


def serve_recording_file(file_path: str, recordings_directory: Path) -> FileResponse:
    """Serve a recording file (video or thumbnail) with security checks."""
    try:
        recordings_path = Path(recordings_directory).resolve()
        requested_path = (recordings_path / file_path).resolve()

        if not requested_path.is_relative_to(recordings_path):
            logger.warning("Path traversal attempt blocked: %s", file_path)
            raise HTTPException(status_code=403, detail="Access denied")

        if not requested_path.exists():
            raise HTTPException(status_code=404, detail="File not found")

        if not requested_path.is_file():
            raise HTTPException(status_code=403, detail="Not a file")

        allowed_extensions = {".mp4", ".jpg", ".jpeg", ".png", ".webm"}
        if requested_path.suffix.lower() not in allowed_extensions:
            logger.warning("Unauthorized file type access attempt: %s", requested_path.suffix)
            raise HTTPException(status_code=403, detail="File type not allowed")

        logger.info("File access: %s", file_path)
        return FileResponse(requested_path)

    except ValueError:
        logger.error("Path validation error for %s", file_path)
        raise HTTPException(status_code=403, detail="Invalid path") from None
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error serving file %s: %s", file_path, e, exc_info=True)
        raise HTTPException(status_code=500, detail="Internal server error") from e
