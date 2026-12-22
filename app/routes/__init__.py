"""FastAPI route modules for Atlas HTTP/SSE endpoints."""

from .approvals import router as approvals_router
from .chat import router as chat_router
from .ingest import router as ingest_router
from .observability import router as observability_router
from .sessions import router as sessions_router
from .system import router as system_router

__all__ = [
    "approvals_router",
    "chat_router",
    "ingest_router",
    "observability_router",
    "sessions_router",
    "system_router",
]
