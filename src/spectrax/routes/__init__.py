"""Route modules for the SpectraX API."""

from .mediamtx_auth import router as mediamtx_auth_router
from .v1 import public_router as v1_public_router, router as v1_router

__all__ = ["mediamtx_auth_router", "v1_public_router", "v1_router"]
