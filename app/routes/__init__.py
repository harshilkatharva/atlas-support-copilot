"""FastAPI route modules for Atlas HTTP/SSE endpoints."""

from .chat import router as chat_router
from .ingest import router as ingest_router
from .sessions import router as sessions_router
from .system import router as system_router

__all__ = [
    "chat_router",
    "ingest_router",
    "sessions_router",
    "system_router",
]
