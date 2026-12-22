"""Runtime dependency initialization and health check helpers for the FastAPI app."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from fastapi import FastAPI, Request

from agent import AgentRuntime, EvidenceReflector
from agent.approvals import (
    ApprovalService,
    ApprovalStoreProtocol,
    InMemoryApprovalStore,
    PostgresApprovalStore,
)
from core.config import get_settings
from gateway.budgets import BudgetTracker
from gateway.circuit_breaker import CircuitBreaker
from gateway.embedding import EmbeddingService
from gateway.llm import LLMProviderManager
from gateway.observability import get_logger, safe_log
from gateway.traces import InMemoryTraceStore, PostgresTraceStore, TraceStoreProtocol
from guardrails import GuardrailService
from ingest.pipeline import IngestionPipeline
from mcp_server.client import MCPToolClient
from memory.in_memory_store import InMemorySessionStore
from memory.manager import SessionMemoryManager
from memory.postgres_store import PostgresSessionStore
from memory.protocol import SessionStoreProtocol
from rag.service import RAGChatService
from retrieval.pgvector_store import PGVectorStoreAdapter
from retrieval.reranker import CrossEncoderReranker
from retrieval.service import RetrievalService

from .rate_limit import TenantRateLimiter

_logger = get_logger("atlas.app.dependencies")


class _SchemaInitializable(Protocol):
    async def initialize_schema(self) -> None: ...


@dataclass(frozen=True)
class RuntimeOverrides:
    """Optional pre-built services injected into `create_app` (primarily for tests)."""

    retrieval_service: RetrievalService | None = None
    llm_service: LLMProviderManager | None = None
    memory_manager: SessionMemoryManager | None = None
    ingestion_pipeline: IngestionPipeline | None = None
    vector_store: PGVectorStoreAdapter | None = None
    session_store: SessionStoreProtocol | None = None
    mcp_client: MCPToolClient | None = None
    approval_store: ApprovalStoreProtocol | None = None
    approval_service: ApprovalService | None = None
    agent_runtime: AgentRuntime | None = None
    guardrail_service: GuardrailService | None = None
    rate_limiter: TenantRateLimiter | None = None
    budget_tracker: BudgetTracker | None = None
    trace_store: TraceStoreProtocol | None = None
    circuit_breaker: CircuitBreaker | None = None
    db_health_check: Callable[[], bool | Awaitable[bool]] | None = None


async def default_db_health_check() -> bool:
    """Run a lightweight `SELECT 1` connectivity check against PostgreSQL."""
    import psycopg

    settings = get_settings()
    async with (
        await psycopg.AsyncConnection.connect(
            settings.psycopg_dsn(),
            connect_timeout=3,
        ) as conn,
        conn.cursor() as cur,
    ):
        await cur.execute("SELECT 1")
        row = await cur.fetchone()
    return bool(row and row[0] == 1)


async def _init_store_schema(store: _SchemaInitializable | None, label: str) -> None:
    if store is None:
        return
    try:
        await store.initialize_schema()
    except Exception as err:
        safe_log(
            _logger,
            logging.WARNING,
            f"{label} schema initialization deferred: {err}",
        )


def configure_runtime_overrides(fastapi_app: FastAPI, overrides: RuntimeOverrides) -> None:
    """Attach optional pre-built runtime dependency overrides to `app.state`."""
    fastapi_app.state._runtime_overrides = overrides
    fastapi_app.state._initialized = False


async def initialize_app_state(fastapi_app: FastAPI) -> None:
    """Lazily initialize stores, RAG service, ingestion pipeline, and health check."""
    if getattr(fastapi_app.state, "_initialized", False):
        return

    overrides: RuntimeOverrides = getattr(
        fastapi_app.state, "_runtime_overrides", RuntimeOverrides()
    )
    settings = get_settings()

    active_circuit_breaker = overrides.circuit_breaker or CircuitBreaker()
    active_budget_tracker = overrides.budget_tracker or BudgetTracker()
    active_llm = overrides.llm_service or LLMProviderManager(
        circuit_breaker=active_circuit_breaker,
        budget_tracker=active_budget_tracker,
    )
    active_guardrails = overrides.guardrail_service or GuardrailService()
    active_rate_limiter = overrides.rate_limiter or TenantRateLimiter()

    active_vector_store = overrides.vector_store
    if active_vector_store is None and (
        overrides.retrieval_service is None or overrides.ingestion_pipeline is None
    ):
        active_vector_store = PGVectorStoreAdapter(
            dimensions=settings.embedding_dimensions,
            connection_string=settings.database_url,
        )

    active_session_store: SessionStoreProtocol | None = overrides.session_store
    if active_session_store is None and overrides.memory_manager is None:
        active_session_store = PostgresSessionStore(connection_string=settings.database_url)

    await _init_store_schema(active_vector_store, "Vector store")
    await _init_store_schema(active_session_store, "Session store")

    active_approval_store: ApprovalStoreProtocol | None = overrides.approval_store
    if active_approval_store is None and (
        overrides.approval_service is None or overrides.agent_runtime is None
    ):
        active_approval_store = (
            PostgresApprovalStore(connection_string=settings.database_url)
            if isinstance(active_session_store, PostgresSessionStore)
            else InMemoryApprovalStore()
        )
    await _init_store_schema(
        active_approval_store if isinstance(active_approval_store, PostgresApprovalStore) else None,
        "Approval store",
    )

    active_trace_store: TraceStoreProtocol = overrides.trace_store or (
        PostgresTraceStore(connection_string=settings.database_url)
        if isinstance(active_session_store, PostgresSessionStore)
        else InMemoryTraceStore(export_path=settings.trace_export_path)
    )
    await _init_store_schema(
        active_trace_store if isinstance(active_trace_store, PostgresTraceStore) else None,
        "Trace store",
    )

    active_embedding_service: EmbeddingService | None = None
    if overrides.retrieval_service is None or overrides.ingestion_pipeline is None:
        with contextlib.suppress(Exception):
            active_embedding_service = EmbeddingService()

    active_retrieval = overrides.retrieval_service
    if active_retrieval is None and active_vector_store is not None:
        reranker = CrossEncoderReranker() if settings.enable_reranking else None
        if reranker is not None:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(reranker.warm_up)
        active_retrieval = RetrievalService(
            store=active_vector_store,
            embedding_service=active_embedding_service,
            reranker=reranker,
            enable_reranking=settings.enable_reranking,
        )

    active_memory = overrides.memory_manager
    if active_memory is None:
        store_to_use = active_session_store or InMemorySessionStore()
        active_memory = SessionMemoryManager(store=store_to_use, llm_service=active_llm)

    active_ingest = overrides.ingestion_pipeline
    if (
        active_ingest is None
        and active_vector_store is not None
        and active_embedding_service is not None
    ):
        active_ingest = IngestionPipeline(
            store=active_vector_store,
            embedding_service=active_embedding_service,
        )

    active_mcp_client = overrides.mcp_client or MCPToolClient()
    active_approval_service = overrides.approval_service
    if active_approval_service is None and active_approval_store is not None:
        active_approval_service = ApprovalService(
            store=active_approval_store,
            mcp_client=active_mcp_client,
            memory_manager=active_memory,
        )

    active_agent_runtime = overrides.agent_runtime
    if active_agent_runtime is None and active_retrieval is not None:
        active_agent_runtime = AgentRuntime(
            retrieval_service=active_retrieval,
            mcp_client=active_mcp_client,
            llm_service=active_llm,
            memory_manager=active_memory,
            reflector=EvidenceReflector(llm_service=active_llm),
        )

    fastapi_app.state.llm_service = active_llm
    fastapi_app.state.vector_store = active_vector_store
    fastapi_app.state.session_store = active_session_store
    fastapi_app.state.retrieval_service = active_retrieval
    fastapi_app.state.memory_manager = active_memory
    fastapi_app.state.ingestion_pipeline = active_ingest
    fastapi_app.state.mcp_client = active_mcp_client
    fastapi_app.state.approval_store = active_approval_store
    fastapi_app.state.approval_service = active_approval_service
    fastapi_app.state.agent_runtime = active_agent_runtime
    fastapi_app.state.guardrail_service = active_guardrails
    fastapi_app.state.rate_limiter = active_rate_limiter
    fastapi_app.state.budget_tracker = active_budget_tracker
    fastapi_app.state.trace_store = active_trace_store
    fastapi_app.state.circuit_breaker = active_circuit_breaker
    fastapi_app.state.rag_service = (
        RAGChatService(
            retrieval_service=active_retrieval,
            llm_service=active_llm,
            memory_manager=active_memory,
        )
        if active_retrieval is not None
        else None
    )
    fastapi_app.state.db_health_check = overrides.db_health_check or default_db_health_check
    fastapi_app.state._initialized = True


async def ensure_initialized(request: Request) -> None:
    """FastAPI dependency guaranteeing runtime services are initialized."""
    await initialize_app_state(request.app)


__all__ = [
    "RuntimeOverrides",
    "configure_runtime_overrides",
    "default_db_health_check",
    "ensure_initialized",
    "initialize_app_state",
]
