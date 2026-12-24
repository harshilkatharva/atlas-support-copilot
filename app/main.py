"""Minimal FastAPI application factory and ASGI entrypoint for Atlas Support Copilot."""

from __future__ import annotations

import math
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from core.config import get_settings
from gateway.exceptions import (
    ApprovalConflictError,
    ApprovalNotFoundError,
    BudgetExceededError,
    GuardrailViolationError,
    MemoryValidationError,
    RateLimitExceededError,
    TenantIsolationError,
    ToolValidationError,
)
from gateway.llm import LLMProviderManager
from gateway.observability import configure_logging, install_health_log_filter
from ingest.pipeline import IngestionPipeline
from memory.manager import SessionMemoryManager
from memory.protocol import SessionStoreProtocol
from retrieval.pgvector_store import PGVectorStoreAdapter
from retrieval.service import RetrievalService

from .dependencies import (
    RuntimeOverrides,
    close_app_state,
    configure_runtime_overrides,
    initialize_app_state,
)
from .routes import (
    approvals_router,
    chat_router,
    ingest_router,
    observability_router,
    sessions_router,
    system_router,
)

_STATIC_DIR = Path(__file__).parent / "static"


@asynccontextmanager
async def _lifespan(fastapi_app: FastAPI) -> AsyncIterator[None]:
    await initialize_app_state(fastapi_app)
    try:
        yield
    finally:
        await close_app_state(fastapi_app)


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

    @fastapi_app.exception_handler(ApprovalNotFoundError)
    async def _approval_not_found_handler(
        request: Request,
        exc: ApprovalNotFoundError,
    ) -> JSONResponse:
        del request
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"detail": str(exc) or "Approval request not found."},
        )

    @fastapi_app.exception_handler(ApprovalConflictError)
    async def _approval_conflict_handler(
        request: Request,
        exc: ApprovalConflictError,
    ) -> JSONResponse:
        del request
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={"detail": str(exc) or "Approval request is already finalized."},
        )

    @fastapi_app.exception_handler(ToolValidationError)
    async def _tool_validation_handler(
        request: Request,
        exc: ToolValidationError,
    ) -> JSONResponse:
        del request
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content={"detail": str(exc) or "Invalid tool arguments."},
        )

    @fastapi_app.exception_handler(BudgetExceededError)
    async def _budget_exceeded_handler(
        request: Request,
        exc: BudgetExceededError,
    ) -> JSONResponse:
        del request
        return JSONResponse(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            content={
                "detail": str(exc) or "Configured spend budget exceeded.",
                "scope": exc.scope,
            },
        )

    @fastapi_app.exception_handler(RateLimitExceededError)
    async def _rate_limit_handler(
        request: Request,
        exc: RateLimitExceededError,
    ) -> JSONResponse:
        del request
        retry_after = str(max(1, math.ceil(exc.retry_after_seconds)))
        return JSONResponse(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            headers={"Retry-After": retry_after},
            content={"detail": str(exc) or "Tenant rate limit exceeded."},
        )

    @fastapi_app.exception_handler(GuardrailViolationError)
    async def _guardrail_handler(
        request: Request,
        exc: GuardrailViolationError,
    ) -> JSONResponse:
        del request
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "detail": str(exc) or "Request blocked by safety guardrails.",
                "category": exc.category,
            },
        )


def create_app(
    *,
    overrides: RuntimeOverrides | None = None,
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
    resolved_overrides = overrides or RuntimeOverrides(
        retrieval_service=retrieval_service,
        llm_service=llm_service,
        memory_manager=memory_manager,
        ingestion_pipeline=ingestion_pipeline,
        vector_store=vector_store,
        session_store=session_store,
        db_health_check=db_health_check,
    )
    configure_runtime_overrides(fastapi_app, resolved_overrides)

    if _STATIC_DIR.exists():
        fastapi_app.mount("/static", StaticFiles(directory=_STATIC_DIR), name="static")

    _register_middleware_and_handlers(fastapi_app)
    configure_logging(level=get_settings().log_level)
    install_health_log_filter()
    for router in (
        system_router,
        ingest_router,
        chat_router,
        approvals_router,
        observability_router,
        sessions_router,
    ):
        fastapi_app.include_router(router)

    return fastapi_app


app = create_app()

__all__ = [
    "app",
    "create_app",
]
