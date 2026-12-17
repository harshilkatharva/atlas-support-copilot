"""Live end-to-end integration test connecting all 6 modular agent components.

Gated by INTEGRATION_TEST=1 (via tests/conftest.py) and requires live Postgres+pgvector and GEMINI_API_KEY.
"""

from __future__ import annotations

import os
import uuid

import httpx
import psycopg
import pytest

from agent import (
    AgentPlanner,
    AgentRuntime,
    AnswerSynthesizer,
    ExecutionBudgetGuard,
    ObservationRefiner,
    StepExecutor,
)
from agent.models import PendingApprovalAction
from core.config import get_settings
from gateway.embedding import EmbeddingService
from gateway.llm.manager import LLMProviderManager
from ingest.models import ParsedDocument
from mcp_server.client import MCPToolClient
from mcp_server.server import MockAPIClient, create_mcp_server
from memory.manager import SessionMemoryManager
from memory.postgres_store import PostgresSessionStore
from mock_api.main import app as mock_api_app
from retrieval.models import DocumentChunk
from retrieval.pgvector_store import PGVectorStoreAdapter
from retrieval.service import RetrievalService

pytestmark = pytest.mark.integration

_PLACEHOLDER_MARKERS = (
    "your-",
    "your_",
    "placeholder",
    "changeme",
    "replace",
    "dummy",
    "test-key",
)


class _CountingASGITransport(httpx.AsyncBaseTransport):
    """Records HTTP requests sent to mock_api during live agent integration."""

    def __init__(self, inner: httpx.ASGITransport) -> None:
        self._inner = inner
        self.requests: list[tuple[str, str]] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((request.method, request.url.path))
        return await self._inner.handle_async_request(request)


def _require_live_config() -> tuple[str, str]:
    """Validate GEMINI_API_KEY and DATABASE_URL loudly when INTEGRATION_TEST=1 is active."""
    settings = get_settings()
    raw_key = getattr(settings, "gemini_api_key", None)
    if raw_key is not None and hasattr(raw_key, "get_secret_value"):
        api_key = str(raw_key.get_secret_value()).strip()
    elif isinstance(raw_key, str):
        api_key = raw_key.strip()
    else:
        api_key = ""

    if not api_key:
        api_key = os.getenv("GEMINI_API_KEY", "").strip()

    lowered = api_key.lower()
    if not api_key or len(api_key) < 10 or any(m in lowered for m in _PLACEHOLDER_MARKERS):
        pytest.fail(
            "INTEGRATION_TEST=1 requires a valid GEMINI_API_KEY in .env or the environment "
            "(read via core.config.get_settings())."
        )

    database_url = (os.getenv("DATABASE_URL") or settings.database_url).strip()
    if not database_url:
        pytest.fail("INTEGRATION_TEST=1 requires DATABASE_URL in .env or the environment.")
    return api_key, database_url


async def test_agent_workflow_live_e2e_clarification_and_approval_gate() -> None:
    """End-to-end live test wiring AgentPlanner, ExecutionBudgetGuard, StepExecutor, ObservationRefiner, AnswerSynthesizer, and AgentRuntime."""
    _, database_url = _require_live_config()
    settings = get_settings()
    dims = settings.embedding_dimensions
    run_tag = uuid.uuid4().hex[:8]
    marker = f"ACME-AGENT-MARKER-{run_tag}"

    pg_store = PGVectorStoreAdapter(dimensions=dims, enforce_tenant_filter=True)
    await pg_store.initialize_schema()

    session_store = PostgresSessionStore(enforce_tenant_filter=True)
    await session_store.initialize_schema()

    embedder = EmbeddingService()
    llm_service = LLMProviderManager()
    memory_manager = SessionMemoryManager(store=session_store, llm_service=llm_service)
    retrieval_service = RetrievalService(
        store=pg_store,
        embedding_service=embedder,
        reranker=None,
        enable_reranking=False,
    )

    counting_transport = _CountingASGITransport(httpx.ASGITransport(app=mock_api_app))
    mcp_client = MCPToolClient(
        create_mcp_server(api_client=MockAPIClient(transport=counting_transport))
    )

    planner = AgentPlanner(llm_service=llm_service)
    budget_guard = ExecutionBudgetGuard()
    step_executor = StepExecutor(retrieval_service=retrieval_service, mcp_client=mcp_client)
    refiner = ObservationRefiner(
        llm_service=llm_service,
        step_executor=step_executor,
        budget_guard=budget_guard,
    )
    synthesizer = AnswerSynthesizer(llm_service=llm_service, memory_manager=memory_manager)
    runtime = AgentRuntime(
        planner=planner,
        retrieval_service=retrieval_service,
        mcp_client=mcp_client,
        llm_service=llm_service,
        memory_manager=memory_manager,
        budget_guard=budget_guard,
        step_executor=step_executor,
        refiner=refiner,
        synthesizer=synthesizer,
    )

    policy_content = (
        f"[{marker}] Acme Pro Monthly customers qualify for a full 100% refund within "
        "14 calendar days of purchase when total compute usage is <= 100 compute hours."
    )
    policy_vec = (await embedder.embed_documents([policy_content]))[0]
    doc_id = f"acme-agent-e2e-refund-{run_tag}"
    policy_doc = ParsedDocument(
        tenant_id="acme",
        doc_id=doc_id,
        title="Acme Agent E2E Refund Policy",
        doc_type="refund_policy",
        version="2.0",
        effective_date="2026-06-01",
        status="active",
        supersedes=None,
        source_path=f"kb/acme/agent_e2e_{run_tag}.md",
        content=policy_content,
        content_hash=f"hash-agent-e2e-{run_tag}",
    )
    policy_chunk = DocumentChunk(
        chunk_id=f"acme-agent-e2e-chunk-{run_tag}",
        doc_id=doc_id,
        tenant_id="acme",
        title=policy_doc.title,
        doc_type=policy_doc.doc_type,
        section="Refund Eligibility",
        version="2.0",
        effective_date="2026-06-01",
        status="active",
        content=policy_content,
        embedding=policy_vec,
    )

    clarify_session_id = f"agent-e2e-clarify-{run_tag}"
    workflow_session_id = f"agent-e2e-workflow-{run_tag}"

    try:
        await pg_store.upsert_document_and_chunks(policy_doc.model_dump(), [policy_chunk])

        # Scenario 1: Clarification flow when query omits any Ticket ID or Order ID.
        clarify_res = await runtime.run(
            request_id=f"req-clarify-{run_tag}",
            tenant_id="acme",
            session_id=clarify_session_id,
            query="Please draft a refund for my order.",
        )
        assert clarify_res.status == "awaiting_user_input"
        assert clarify_res.answer.strip()
        clarify_ctx = await memory_manager.get_context("acme", clarify_session_id)
        assert len(clarify_ctx.messages) == 2

        # Scenario 2: Full connected flow (TKT-1001 -> auto-hydrated ORD-1042 + KB -> APPROVAL_GATE).
        workflow_res = await runtime.run(
            request_id=f"req-workflow-{run_tag}",
            tenant_id="acme",
            session_id=workflow_session_id,
            query=(
                f"Review ticket TKT-1001 under refund policy {marker} and draft an "
                "eligible refund if it qualifies."
            ),
        )
        assert workflow_res.status == "awaiting_approval"
        assert workflow_res.plan is not None
        assert isinstance(workflow_res.pending_action, PendingApprovalAction)
        assert workflow_res.pending_action.tool_name == "draft_refund"
        assert workflow_res.pending_action.tool_args.get("order_id") == "ORD-1042"
        assert ("GET", "/tickets/TKT-1001") in counting_transport.requests
        assert ("GET", "/orders/ORD-1042") in counting_transport.requests
        assert all(path != "/refunds/draft" for _, path in counting_transport.requests)
        assert workflow_res.tokens_used > 0
        assert workflow_res.cost_usd > 0.0
        assert 1 <= workflow_res.step_count <= settings.max_agent_steps
        assert workflow_res.answer.strip()
        assert len(workflow_res.citations) >= 1

        workflow_ctx = await memory_manager.get_context("acme", workflow_session_id)
        assert len(workflow_ctx.messages) >= 2
    finally:
        conn_dsn = database_url.replace("postgresql+psycopg://", "postgresql://")
        async with await psycopg.AsyncConnection.connect(conn_dsn) as conn:
            await conn.execute(
                "DELETE FROM kb_chunks WHERE doc_id LIKE %s",
                (f"%-{run_tag}",),
            )
            await conn.execute(
                "DELETE FROM kb_documents WHERE doc_id LIKE %s",
                (f"%-{run_tag}",),
            )
            await conn.execute(
                "DELETE FROM chat_messages WHERE session_id LIKE %s",
                (f"%-{run_tag}",),
            )
            await conn.execute(
                "DELETE FROM chat_sessions WHERE session_id LIKE %s",
                (f"%-{run_tag}",),
            )
            await conn.commit()
