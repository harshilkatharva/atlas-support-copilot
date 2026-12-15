"""Minimal FastAPI application factory and ASGI entrypoint for Atlas Support Copilot."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from core.config import get_settings
from gateway.exceptions import MemoryValidationError, TenantIsolationError
from gateway.llm import LLMProviderManager
from gateway.observability import configure_logging, install_health_log_filter
from ingest.pipeline import IngestionPipeline
from memory.manager import SessionMemoryManager
from memory.protocol import SessionStoreProtocol
from retrieval.pgvector_store import PGVectorStoreAdapter
from retrieval.service import RetrievalService

from .dependencies import RuntimeOverrides, configure_runtime_overrides, initialize_app_state
from .routes import chat_router, ingest_router, sessions_router, system_router

_STATIC_DIR = Path(__file__).parent / "static"


@asynccontextmanager
async def _lifespan(fastapi_app: FastAPI) -> AsyncIterator[None]:
    await initialize_app_state(fastapi_app)
    yield


def _register_middleware_and_handlers(fastapi_app: FastAPI) -> None:
    @fastapi_app.middleware("http")
    async def _attach_request_id(
        request: Request,
        call_next: Callable[[Request], Awaitable[Any]],
    ) -> Any:
        request_id = request.headers.get("X-Request-ID") or uuid4().hex
        request.state.request_id = request_id
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        return response

    @fastapi_app.exception_handler(TenantIsolationError)
    async def _tenant_isolation_handler(
        request: Request,
        exc: TenantIsolationError,
    ) -> JSONResponse:
        del request
        return JSONResponse(
            status_code=status.HTTP_403_FORBIDDEN,
            content={"detail": str(exc) or "Tenant isolation violation."},
        )

    @fastapi_app.exception_handler(MemoryValidationError)
    async def _memory_validation_handler(
        request: Request,
        exc: MemoryValidationError,
    ) -> JSONResponse:
        del request
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content={"detail": str(exc) or "Invalid session memory request."},
        )


def create_app(
    *,
    retrieval_service: RetrievalService | None = None,
    llm_service: LLMProviderManager | None = None,
    memory_manager: SessionMemoryManager | None = None,
    ingestion_pipeline: IngestionPipeline | None = None,
    vector_store: PGVectorStoreAdapter | None = None,
    session_store: SessionStoreProtocol | None = None,
    db_health_check: Callable[[], bool | Awaitable[bool]] | None = None,
) -> FastAPI:
    """Create and configure the Atlas FastAPI application."""
    fastapi_app = FastAPI(
        title="Atlas Support Copilot",
        version="0.1.0",
        lifespan=_lifespan,
    )
    configure_runtime_overrides(
        fastapi_app,
        RuntimeOverrides(
            retrieval_service=retrieval_service,
            llm_service=llm_service,
            memory_manager=memory_manager,
            ingestion_pipeline=ingestion_pipeline,
            vector_store=vector_store,
            session_store=session_store,
            db_health_check=db_health_check,
        ),
    )

    if _STATIC_DIR.exists():
        fastapi_app.mount("/static", StaticFiles(directory=_STATIC_DIR), name="static")

    _register_middleware_and_handlers(fastapi_app)
    configure_logging(level=get_settings().log_level)
    install_health_log_filter()
    for router in (system_router, ingest_router, chat_router, sessions_router):
        fastapi_app.include_router(router)

    return fastapi_app


app = create_app()

__all__ = [
    "app",
    "create_app",
]
