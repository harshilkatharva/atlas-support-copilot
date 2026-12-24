"""Runtime dependency initialization and health check helpers for the FastAPI app."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

import httpx
from fastapi import FastAPI, Request

from agent import AgentRuntime, EvidenceReflector
from agent.approvals import (
    ApprovalService,
    ApprovalStoreProtocol,
    InMemoryApprovalStore,
    PostgresApprovalStore,
)
from core.config import get_settings
from gateway.budgets import BudgetTracker, PostgresBudgetStore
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
    mcp_health_check: Callable[[], bool | Awaitable[bool]] | None = None


async def default_db_health_check() -> bool:
    """Verify PostgreSQL connectivity, pgvector extension, and indexed schema readiness."""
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
        if not row or row[0] != 1:
            return False

        await cur.execute("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
        vec_row = await cur.fetchone()
        if not vec_row or vec_row[0] != 1:
            return False

        await cur.execute(
            "SELECT 1 FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_name = 'kb_chunks'"
        )
        tbl_row = await cur.fetchone()
    return bool(tbl_row and tbl_row[0] == 1)


async def default_mcp_health_check() -> bool:
    """Verify `mock_api /healthz` reachability when `MOCK_API_URL` is configured."""
    settings = get_settings()
    mock_url = (settings.mock_api_url or "").strip().rstrip("/")
    if not mock_url:
        return True
    async with httpx.AsyncClient(timeout=2.0) as client:
        resp = await client.get(f"{mock_url}/healthz")
    return resp.status_code == 200


async def _init_store_schema(store: _SchemaInitializable | None, label: str) -> bool:
    if store is None:
        return True
    try:
        await store.initialize_schema()
        return True
    except Exception as err:
        safe_log(
            _logger,
            logging.WARNING,
            f"{label} schema initialization deferred: {err}",
        )
        return False


def _extract_role_from_dsn(dsn: str) -> str | None:
    try:
        from urllib.parse import urlparse

        parsed = urlparse(dsn)
        return parsed.username
    except Exception:
        return None


async def _grant_runtime_role_privileges(admin_dsn: str, runtime_role: str | None) -> None:
    """Ensure non-superuser runtime role has DML grants across existing public tables."""
    if not runtime_role or runtime_role == "atlas":
        return
    import re

    import psycopg

    if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", runtime_role):
        return
    sql = (
        f"GRANT USAGE ON SCHEMA public TO {runtime_role}; "
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {runtime_role}; "
        f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {runtime_role};"
    )
    async with await psycopg.AsyncConnection.connect(admin_dsn, connect_timeout=3) as conn:
        async with conn.cursor() as cur:
            await cur.execute(sql)
        await conn.commit()


async def _attach_connection_pool(fastapi_app: FastAPI) -> None:
    """Create and open a shared `AsyncConnectionPool` once PostgreSQL is reachable."""
    if getattr(fastapi_app.state, "db_pool", None) is not None:
        return
    targets = list(getattr(fastapi_app.state, "_pool_targets", []))
    if not targets:
        return
    settings = get_settings()
    try:
        from psycopg_pool import AsyncConnectionPool

        pool = AsyncConnectionPool(
            conninfo=settings.psycopg_dsn(),
            min_size=1,
            max_size=10,
            open=False,
            kwargs={"connect_timeout": 3},
        )
        await pool.open()
        async with pool.connection() as conn, conn.cursor() as cur:
            await cur.execute("SELECT 1")
    except Exception as err:
        with contextlib.suppress(Exception):
            if "pool" in locals():
                await pool.close()
        safe_log(
            _logger,
            logging.WARNING,
            f"PostgreSQL connection pool unavailable; using per-request connections: {err}",
        )
        return

    fastapi_app.state.db_pool = pool
    for store in targets:
        if hasattr(store, "_connection_pool"):
            store._connection_pool = pool


async def _run_schema_initializations(fastapi_app: FastAPI) -> None:
    pending: list[tuple[_SchemaInitializable, str]] = list(
        getattr(fastapi_app.state, "_pending_schema_inits", [])
    )
    if not pending:
        fastapi_app.state._schema_pending = False
        return

    still_pending: list[tuple[_SchemaInitializable, str]] = []
    for store, label in pending:
        if not await _init_store_schema(store, label):
            still_pending.append((store, label))

    settings = get_settings()
    admin_dsn = settings.admin_psycopg_dsn()
    runtime_dsn = settings.psycopg_dsn()
    if not still_pending and admin_dsn != runtime_dsn:
        try:
            await _grant_runtime_role_privileges(admin_dsn, _extract_role_from_dsn(runtime_dsn))
        except Exception as err:
            safe_log(
                _logger,
                logging.WARNING,
                f"Runtime role privilege grant deferred: {err}",
            )

    if not still_pending:
        await _attach_connection_pool(fastapi_app)
        budget_tracker = getattr(fastapi_app.state, "budget_tracker", None)
        if isinstance(budget_tracker, BudgetTracker) and budget_tracker.store is not None:
            with contextlib.suppress(Exception):
                await budget_tracker.sync_from_store()

    fastapi_app.state._pending_schema_inits = still_pending
    fastapi_app.state._schema_pending = bool(still_pending)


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
    active_llm = overrides.llm_service or LLMProviderManager(
        circuit_breaker=active_circuit_breaker,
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

    active_approval_store: ApprovalStoreProtocol | None = overrides.approval_store
    if active_approval_store is None and (
        overrides.approval_service is None or overrides.agent_runtime is None
    ):
        active_approval_store = (
            PostgresApprovalStore(connection_string=settings.database_url)
            if isinstance(active_session_store, PostgresSessionStore)
            else InMemoryApprovalStore()
        )

    active_trace_store: TraceStoreProtocol = overrides.trace_store or (
        PostgresTraceStore(connection_string=settings.database_url)
        if isinstance(active_session_store, PostgresSessionStore)
        else InMemoryTraceStore(export_path=settings.trace_export_path)
    )

    active_budget_store: PostgresBudgetStore | None = (
        PostgresBudgetStore(connection_string=settings.database_url)
        if isinstance(active_session_store, PostgresSessionStore)
        and overrides.budget_tracker is None
        else None
    )
    active_budget_tracker = overrides.budget_tracker or BudgetTracker(store=active_budget_store)

    pool_targets: list[Any] = [
        store
        for store in (
            active_vector_store if isinstance(active_vector_store, PGVectorStoreAdapter) else None,
            active_session_store
            if isinstance(active_session_store, PostgresSessionStore)
            else None,
            active_approval_store
            if isinstance(active_approval_store, PostgresApprovalStore)
            else None,
            active_trace_store if isinstance(active_trace_store, PostgresTraceStore) else None,
            active_budget_store,
        )
        if store is not None
    ]

    schema_dsn = settings.admin_psycopg_dsn()
    use_admin_for_schema = schema_dsn != settings.psycopg_dsn()
    schema_targets: list[tuple[_SchemaInitializable, str]] = []
    if isinstance(active_vector_store, PGVectorStoreAdapter):
        schema_targets.append(
            (
                PGVectorStoreAdapter(
                    dimensions=settings.embedding_dimensions,
                    connection_string=schema_dsn,
                )
                if use_admin_for_schema
                else active_vector_store,
                "Vector store",
            )
        )
    if isinstance(active_session_store, PostgresSessionStore):
        schema_targets.append(
            (
                PostgresSessionStore(connection_string=schema_dsn)
                if use_admin_for_schema
                else active_session_store,
                "Session store",
            )
        )
    if isinstance(active_approval_store, PostgresApprovalStore):
        schema_targets.append(
            (
                PostgresApprovalStore(connection_string=schema_dsn)
                if use_admin_for_schema
                else active_approval_store,
                "Approval store",
            )
        )
    if isinstance(active_trace_store, PostgresTraceStore):
        schema_targets.append(
            (
                PostgresTraceStore(connection_string=schema_dsn)
                if use_admin_for_schema
                else active_trace_store,
                "Trace store",
            )
        )
    if active_budget_store is not None:
        schema_targets.append(
            (
                PostgresBudgetStore(connection_string=schema_dsn)
                if use_admin_for_schema
                else active_budget_store,
                "Budget store",
            )
        )

    fastapi_app.state.budget_tracker = active_budget_tracker
    fastapi_app.state.db_pool = None
    fastapi_app.state._pool_targets = pool_targets
    fastapi_app.state._pending_schema_inits = schema_targets
    fastapi_app.state._schema_lock = asyncio.Lock()
    await _run_schema_initializations(fastapi_app)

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
            guardrail_service=active_guardrails,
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
            guardrail_service=active_guardrails,
        )
        if active_retrieval is not None
        else None
    )
    fastapi_app.state.db_health_check = overrides.db_health_check or default_db_health_check
    fastapi_app.state.mcp_health_check = overrides.mcp_health_check or default_mcp_health_check
    fastapi_app.state._initialized = True


async def close_app_state(fastapi_app: FastAPI) -> None:
    """Close shared PostgreSQL connection pool on application shutdown."""
    pool = getattr(fastapi_app.state, "db_pool", None)
    if pool is not None:
        with contextlib.suppress(Exception):
            await pool.close()
        fastapi_app.state.db_pool = None


async def ensure_initialized(request: Request) -> None:
    """FastAPI dependency guaranteeing runtime services and deferred schemas are ready."""
    await initialize_app_state(request.app)
    if getattr(request.app.state, "_schema_pending", False):
        lock: asyncio.Lock | None = getattr(request.app.state, "_schema_lock", None)
        if lock is not None:
            async with lock:
                if getattr(request.app.state, "_schema_pending", False):
                    await _run_schema_initializations(request.app)


__all__ = [
    "RuntimeOverrides",
    "close_app_state",
    "configure_runtime_overrides",
    "default_db_health_check",
    "default_mcp_health_check",
    "ensure_initialized",
    "initialize_app_state",
]
