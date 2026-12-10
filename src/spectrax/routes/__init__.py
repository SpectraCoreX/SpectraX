"""Route modules for the video feed API."""

# Import all route modules
from .video import router as video_router
from .pages import router as pages_router
from .files import router as files_router
from .recordings import router as recordings_router
from .statistics import router as statistics_router
from .auth import router as auth_router
from .mediamtx_auth import router as mediamtx_auth_router
from .v1 import public_router as v1_public_router, router as v1_router

# Export all routers
__all__ = [
    "video_router",
    "pages_router", 
    "files_router",
    "recordings_router",
    "statistics_router",
    "auth_router",
    "mediamtx_auth_router",
    "v1_public_router",
    "v1_router",
]
