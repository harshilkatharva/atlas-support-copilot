"""Blind specification tests for app (C1, C4 API edge, C5, C6, C7 SSE, and ADR-008 Web UI)."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections.abc import AsyncIterator
from types import TracebackType
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from agent import AgentRuntime
from agent.approvals import ApprovalService, InMemoryApprovalStore
from agent.models import ExecutionPlan, PlanStep
from app.dependencies import RuntimeOverrides
from app.main import create_app
from app.schemas import (
    ChatRequest,
    ChatResponse,
    Citation,
    HealthResponse,
    IngestRequest,
    IngestResponse,
    ReadyResponse,
    SessionHistoryResponse,
)
from app.sse_client import parse_sse_lines
from core.config import reset_settings
from gateway.llm.manager import LLMProviderManager
from gateway.llm.models import ChatMessage, LLMResponse, LLMUsage
from ingest.models import IngestResult
from ingest.pipeline import IngestionPipeline
from memory.in_memory_store import InMemorySessionStore
from memory.manager import SessionMemoryManager
from rag.models import GroundedAnswerOutput
from rag.service import RAGChatService
from retrieval.models import RetrievalQuery, RetrievalResponse, RetrievalResult
from retrieval.service import RetrievalService
from tests.unit.agent.conftest import (
    DummyLLMProvider,
    make_mcp_client,
    make_retrieval_service,
    make_sample_chunk,
)


class _DummyAsyncCursor:
    async def __aenter__(self) -> _DummyAsyncCursor:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        del exc_type, exc, tb

    async def execute(self, sql: str, params: Any = None) -> None:
        del sql, params

    async def fetchone(self) -> tuple[int]:
        return (1,)

    async def fetchall(self) -> list[Any]:
        return []


class _DummyAsyncConnection:
    async def __aenter__(self) -> _DummyAsyncConnection:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        del exc_type, exc, tb

    def cursor(self, **kwargs: Any) -> _DummyAsyncCursor:
        del kwargs
        return _DummyAsyncCursor()

    async def execute(self, sql: str, params: Any = None) -> _DummyAsyncCursor:
        del sql, params
        return _DummyAsyncCursor()

    async def commit(self) -> None:
        return None


def _patch_runtime_dependencies(
    monkeypatch: pytest.MonkeyPatch,
    *,
    db_healthy: bool = True,
    mcp_healthy: bool = True,
    retrieval_map: dict[str, list[RetrievalResult]] | None = None,
    llm_answer: str = "Acme active refund window is 14 calendar days and <= 100 compute hours [acme-refund-v2].",
    llm_parsed: Any = None,
    llm_stream_tokens: list[str] | None = None,
    captured_llm_messages: list[list[ChatMessage]] | None = None,
) -> SessionMemoryManager:
    """Patch Postgres, retrieval, LLM, memory, and ingestion boundaries for isolated API tests."""
    memory = SessionMemoryManager(store=InMemorySessionStore())
    results_by_tenant = retrieval_map if retrieval_map is not None else {}
    tokens = (
        llm_stream_tokens if llm_stream_tokens is not None else ["Acme ", "refund ", "is 14 days."]
    )

    async def _fake_connect(*args: Any, **kwargs: Any) -> _DummyAsyncConnection:
        del args, kwargs
        if not db_healthy:
            raise ConnectionError("Simulated PostgreSQL outage")
        return _DummyAsyncConnection()

    async def _fake_mcp_health() -> bool:
        return mcp_healthy

    async def _fake_search(self: RetrievalService, query: RetrievalQuery) -> RetrievalResponse:
        del self
        tenant_hits = list(results_by_tenant.get(query.tenant_id, []))
        return RetrievalResponse(
            tenant_id=query.tenant_id,
            query=query.query,
            results=tenant_hits[: query.top_k],
            degraded_to_sparse=False,
            reranked=False,
        )

    async def _fake_complete(
        self: LLMProviderManager,
        messages: list[ChatMessage],
        *,
        provider: str | None = None,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        response_schema: Any = None,
    ) -> LLMResponse:
        del self, provider, model, temperature, max_tokens
        if captured_llm_messages is not None:
            captured_llm_messages.append(list(messages))
        parsed_obj = llm_parsed if response_schema is not None else None
        content_text = (
            parsed_obj.model_dump_json()
            if parsed_obj is not None and hasattr(parsed_obj, "model_dump_json")
            else llm_answer
        )
        return LLMResponse(
            content=content_text,
            model="fake-gemini-flash",
            provider="google",
            usage=LLMUsage(prompt_tokens=80, completion_tokens=20, total_tokens=100),
            latency_ms=5.0,
            parsed=parsed_obj,
        )

    async def _fake_stream(
        self: LLMProviderManager,
        messages: list[ChatMessage],
        *,
        provider: str | None = None,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> AsyncIterator[str]:
        del self, provider, model, temperature, max_tokens
        if captured_llm_messages is not None:
            captured_llm_messages.append(list(messages))
        for tok in tokens:
            yield tok

    orig_get_context = SessionMemoryManager.get_context
    orig_add_turn = SessionMemoryManager.add_turn

    async def _fake_get_context(
        self: SessionMemoryManager,
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        del self
        return await orig_get_context(memory, *args, **kwargs)

    async def _fake_add_turn(
        self: SessionMemoryManager,
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        del self
        return await orig_add_turn(memory, *args, **kwargs)

    async def _fake_ingest_directory(
        self: IngestionPipeline,
        kb_dir: Any,
        *,
        tenant_id: str = "all",
        force_reindex: bool = False,
    ) -> IngestResult:
        del self, kb_dir, tenant_id, force_reindex
        return IngestResult(
            documents_processed=4,
            chunks_created=16,
            skipped=1,
            warnings=["sample warning"],
        )

    monkeypatch.setattr("psycopg.AsyncConnection.connect", _fake_connect)
    monkeypatch.setattr("app.routes.system.default_mcp_health_check", _fake_mcp_health)
    monkeypatch.setattr("app.dependencies.default_mcp_health_check", _fake_mcp_health)
    monkeypatch.setattr(RetrievalService, "search", _fake_search)
    monkeypatch.setattr(LLMProviderManager, "complete", _fake_complete)
    monkeypatch.setattr(LLMProviderManager, "stream", _fake_stream)
    monkeypatch.setattr(SessionMemoryManager, "get_context", _fake_get_context)
    monkeypatch.setattr(SessionMemoryManager, "add_turn", _fake_add_turn)
    monkeypatch.setattr(IngestionPipeline, "ingest_directory", _fake_ingest_directory)
    return memory


def _acme_refund_chunk() -> RetrievalResult:
    return RetrievalResult(
        chunk_id="acme-v2-chunk-1",
        doc_id="acme-refund-v2",
        tenant_id="acme",
        section="Eligibility",
        version="2.0",
        effective_date="2026-06-01",
        status="active",
        content="Active refund window is 14 calendar days and <= 100 compute hours.",
        score=0.94,
    )


def test_app_schemas_contract() -> None:
    """Pydantic v2 request and response schemas validate required fields and defaults."""
    citation = Citation(
        doc_id="acme-refund-v2",
        chunk_id="acme-v2-chunk-1",
        section="Eligibility",
        version="2.0",
    )
    chat_req = ChatRequest(query="What is the refund window?", session_id="s-1")
    assert chat_req.stream is False
    assert chat_req.top_k == 5
    assert chat_req.include_superseded is False

    chat_resp = ChatResponse(
        request_id="req-1",
        tenant_id="acme",
        session_id="s-1",
        answer="14 calendar days.",
        citations=[citation],
        abstained=False,
        status="ok",
        session_compacted=False,
        session_summary="",
        degraded_to_sparse=False,
        user_pinned=True,
        pin_reason="user_goal",
    )
    assert chat_resp.citations[0].doc_id == "acme-refund-v2"
    assert chat_resp.user_pinned is True
    assert chat_resp.pin_reason == "user_goal"

    ingest_req = IngestRequest()
    assert ingest_req.tenant_id == "all"
    assert ingest_req.path == "kb"
    assert ingest_req.force_reindex is False

    assert HealthResponse(status="ok").status == "ok"
    ready_resp = ReadyResponse(
        status="ready",
        postgres=True,
        config=True,
        details={"postgres": "ok"},
    )
    assert ready_resp.status == "ready"
    assert ready_resp.postgres is True
    assert ready_resp.config is True
    assert (
        IngestResponse(
            documents_processed=1, chunks_created=2, skipped=0, warnings=[]
        ).chunks_created
        == 2
    )
    assert (
        SessionHistoryResponse(
            tenant_id="acme",
            session_id="s-1",
            summary="",
            messages=[],
            total_tokens=0,
            compacted_count=0,
        ).tenant_id
        == "acme"
    )


def test_healthz_readyz_and_openapi_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    """GET /healthz, GET /readyz (200 and 503), and OpenAPI paths behave per contract."""
    _patch_runtime_dependencies(monkeypatch, db_healthy=True)
    app = create_app()
    assert RAGChatService is not None

    with TestClient(app) as client:
        health = client.get("/healthz")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"

        ready = client.get("/readyz")
        assert ready.status_code == 200

        openapi = client.get("/openapi.json")
        assert openapi.status_code == 200
        paths = openapi.json()["paths"]
        for expected_path in ("/chat", "/ingest", "/healthz", "/readyz"):
            assert expected_path in paths

    _patch_runtime_dependencies(monkeypatch, db_healthy=False)
    unhealthy_app = create_app()
    with TestClient(unhealthy_app) as client:
        not_ready = client.get("/readyz")
        assert not_ready.status_code == 503


def test_readyz_checks_pgvector_and_mcp_reachability(monkeypatch: pytest.MonkeyPatch) -> None:
    """GET /readyz reports pgvector and mcp checks and returns 503 when MCP is unreachable."""
    _patch_runtime_dependencies(monkeypatch, db_healthy=True, mcp_healthy=True)
    healthy_app = create_app()
    with TestClient(healthy_app) as client:
        ready = client.get("/readyz")
        assert ready.status_code == 200
        body = ready.json()
        assert body["checks"]["pgvector"] == "ok"
        assert body["checks"]["mcp"] == "ok"

    _patch_runtime_dependencies(monkeypatch, db_healthy=True, mcp_healthy=False)
    mcp_down_app = create_app()
    with TestClient(mcp_down_app) as client:
        not_ready = client.get("/readyz")
        assert not_ready.status_code == 503
        body = not_ready.json()
        assert body["checks"]["mcp"] != "ok"


def test_small_web_ui_endpoints_and_static_assets(monkeypatch: pytest.MonkeyPatch) -> None:
    """GET / and GET /ui serve lightweight HTML UI with tenants, SSE, citations, and session UI."""
    _patch_runtime_dependencies(monkeypatch)
    app = create_app()

    with TestClient(app) as client:
        root_resp = client.get("/")
        ui_resp = client.get("/ui")
        assert root_resp.status_code == 200
        assert ui_resp.status_code == 200
        assert "text/html" in root_resp.headers["content-type"]
        assert "text/html" in ui_resp.headers["content-type"]

        html = root_resp.text
        combined_ui = html
        asset_paths = re.findall(r"""(?:src|href)=["'](/static/[^"']+)["']""", html)
        for asset_path in asset_paths:
            asset_resp = client.get(asset_path)
            assert asset_resp.status_code == 200
            combined_ui += "\n" + asset_resp.text

        lower_ui = combined_ui.lower()
        for tenant in ("acme", "globex", "initech", "soylent"):
            assert tenant in lower_ui
        assert "/chat" in combined_ui
        assert "citation" in lower_ui
        assert "session" in lower_ui
        assert "stream" in lower_ui or "text/event-stream" in lower_ui


def test_post_ingest_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    """POST /ingest triggers ingestion pipeline and returns IngestResponse counts."""
    _patch_runtime_dependencies(monkeypatch)
    app = create_app()

    with TestClient(app) as client:
        resp = client.post(
            "/ingest",
            headers={"X-Tenant-ID": "acme"},
            json={"tenant_id": "acme", "path": "kb", "force_reindex": False},
        )
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["documents_processed"] == 4
        assert payload["chunks_created"] == 16
        assert payload["skipped"] == 1
        assert payload["warnings"] == ["sample warning"]


def test_chat_and_session_tenant_isolation_and_api_key_enforcement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C4 API edge: missing/unknown/mismatched tenant, API key mismatch, and cross-tenant session isolation."""
    _patch_runtime_dependencies(
        monkeypatch,
        retrieval_map={"acme": [_acme_refund_chunk()]},
    )
    app = create_app()

    with TestClient(app) as client:
        # Missing X-Tenant-ID rejected.
        missing_hdr = client.post(
            "/chat",
            json={"query": "Refund window?", "session_id": "sess-1"},
        )
        assert missing_hdr.status_code in {400, 401, 422}

        # Unknown tenant rejected with 403.
        unknown_tenant = client.post(
            "/chat",
            headers={"X-Tenant-ID": "evilcorp"},
            json={"query": "Refund window?", "session_id": "sess-1"},
        )
        assert unknown_tenant.status_code == 403

        # Header vs body tenant_id mismatch rejected with 403.
        mismatch = client.post(
            "/chat",
            headers={"X-Tenant-ID": "acme"},
            json={
                "tenant_id": "globex",
                "query": "Refund window?",
                "session_id": "sess-1",
            },
        )
        assert mismatch.status_code == 403

        # Valid Acme turn succeeds and writes to Acme's session only.
        ok = client.post(
            "/chat",
            headers={"X-Tenant-ID": "acme"},
            json={"query": "Refund window?", "session_id": "shared-sess"},
        )
        assert ok.status_code == 200

        acme_hist = client.get("/sessions/shared-sess", headers={"X-Tenant-ID": "acme"})
        assert acme_hist.status_code == 200
        assert acme_hist.json()["tenant_id"] == "acme"
        assert len(acme_hist.json()["messages"]) == 2

        globex_hist = client.get("/sessions/shared-sess", headers={"X-Tenant-ID": "globex"})
        assert globex_hist.status_code == 200
        assert globex_hist.json()["tenant_id"] == "globex"
        assert globex_hist.json()["messages"] == []

        # Missing or unknown tenant on GET /sessions/{id} fails closed.
        assert client.get("/sessions/shared-sess").status_code in {400, 401, 422}
        assert (
            client.get("/sessions/shared-sess", headers={"X-Tenant-ID": "evilcorp"}).status_code
            == 403
        )

    # Optional X-API-Key enforcement when TENANT_API_KEYS is configured.
    monkeypatch.setenv("TENANT_API_KEYS", json.dumps({"acme": "acme-secret-key"}))
    reset_settings()
    try:
        keyed_app = create_app()
        with TestClient(keyed_app) as client:
            no_key = client.post(
                "/chat",
                headers={"X-Tenant-ID": "acme"},
                json={"query": "Refund window?", "session_id": "sess-key"},
            )
            assert no_key.status_code in {401, 403}

            bad_key = client.post(
                "/chat",
                headers={"X-Tenant-ID": "acme", "X-API-Key": "wrong-key"},
                json={"query": "Refund window?", "session_id": "sess-key"},
            )
            assert bad_key.status_code in {401, 403}

            valid_key = client.post(
                "/chat",
                headers={"X-Tenant-ID": "acme", "X-API-Key": "acme-secret-key"},
                json={"query": "Refund window?", "session_id": "sess-key"},
            )
            assert valid_key.status_code == 200
    finally:
        monkeypatch.delenv("TENANT_API_KEYS", raising=False)
        reset_settings()


async def test_chat_grounded_citations_and_no_answer_abstention(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C5: Grounded answers wrap untrusted blocks and cite retrieved chunks; empty/unsupported context abstains."""
    captured_messages: list[list[ChatMessage]] = []
    chunk = _acme_refund_chunk()
    _patch_runtime_dependencies(
        monkeypatch,
        retrieval_map={"acme": [chunk], "globex": []},
        llm_answer="Acme active refund window is 14 calendar days [acme-refund-v2].",
        captured_llm_messages=captured_messages,
    )
    app = create_app()

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        grounded = await client.post(
            "/chat",
            headers={"X-Tenant-ID": "acme"},
            json={"query": "What is Acme's refund window?", "session_id": "cite-sess"},
        )
        assert grounded.status_code == 200
        body = grounded.json()
        assert body["abstained"] is False
        assert body["tenant_id"] == "acme"
        assert "14 calendar days" in body["answer"]
        assert len(body["citations"]) >= 1
        assert body["citations"][0]["doc_id"] == "acme-refund-v2"
        assert body["citations"][0]["section"] == "Eligibility"
        assert body["citations"][0]["version"] == "2.0"

        # Prompt sent to LLM wraps retrieved evidence in untrusted source delimiters.
        assert captured_messages
        joined_prompt = "\n".join(m.content for m in captured_messages[0])
        assert "untrusted_source_context" in joined_prompt

        # Empty retrieval results -> abstains cleanly with empty citations.
        empty_ctx = await client.post(
            "/chat",
            headers={"X-Tenant-ID": "globex"},
            json={"query": "Unknown topic with zero KB docs?", "session_id": "abstain-1"},
        )
        assert empty_ctx.status_code == 200
        abstain_body = empty_ctx.json()
        assert abstain_body["abstained"] is True
        assert abstain_body["citations"] == []

    # Non-empty retrieved context that does not support answering -> structured sufficient_context=False abstains.
    _patch_runtime_dependencies(
        monkeypatch,
        retrieval_map={"acme": [chunk]},
        llm_parsed=GroundedAnswerOutput(
            answer="I do not have sufficient information in the provided knowledge base to answer that question.",
            sufficient_context=False,
        ),
    )
    app_unsupported = create_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_unsupported),
        base_url="http://testserver",
    ) as client:
        unsupported = await client.post(
            "/chat",
            headers={"X-Tenant-ID": "acme"},
            json={"query": "What is Acme's Mars datacenter zip code?", "session_id": "abstain-2"},
        )
        assert unsupported.status_code == 200
        unsup_body = unsupported.json()
        assert unsup_body["abstained"] is True
        assert unsup_body["citations"] == []

    # Plain-text non-JSON fallback with explicit INSUFFICIENT_CONTEXT: prefix also abstains cleanly.
    _patch_runtime_dependencies(
        monkeypatch,
        retrieval_map={"acme": [chunk]},
        llm_answer="INSUFFICIENT_CONTEXT: No Mars datacenter zip code is documented.",
    )
    app_prefix_abstain = create_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_prefix_abstain),
        base_url="http://testserver",
    ) as client:
        prefix_abstain = await client.post(
            "/chat",
            headers={"X-Tenant-ID": "acme"},
            json={"query": "What is Acme's Mars datacenter zip code?", "session_id": "abstain-3"},
        )
        assert prefix_abstain.status_code == 200
        prefix_body = prefix_abstain.json()
        assert prefix_body["abstained"] is True
        assert prefix_body["citations"] == []


async def test_chat_sse_streaming_and_sse_client_parser(monkeypatch: pytest.MonkeyPatch) -> None:
    """C7: POST /chat with stream=True emits SSE token and done events (citations in done only) and sse_client parses them."""
    _patch_runtime_dependencies(
        monkeypatch,
        retrieval_map={"acme": [_acme_refund_chunk()]},
        llm_stream_tokens=[
            "Acme ",
            "refund ",
            "window is 14 days.",
            "\n<cit",
            'ations_json>{"cited_chunk_ids": ["acme-v2-chunk-1"]}</citations_json>',
        ],
    )
    app = create_app()

    async with (
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
        client.stream(
            "POST",
            "/chat",
            headers={"X-Tenant-ID": "acme"},
            json={
                "query": "What is Acme's refund window?",
                "session_id": "sse-sess",
                "stream": True,
            },
        ) as resp,
    ):
        assert resp.status_code == 200
        assert "text/event-stream" in resp.headers["content-type"]
        raw_lines = [line async for line in resp.aiter_lines()]

    joined_sse = "\n".join(raw_lines)
    assert "event: token" in joined_sse
    assert "event: citation" not in joined_sse
    assert "event: done" in joined_sse
    assert "Acme " in joined_sse
    assert "citations_json" not in joined_sse

    parsed: list[Any] = list(parse_sse_lines(raw_lines))
    assert len(parsed) >= 2
    event_names = [
        item[0]
        if isinstance(item, tuple)
        else (item.get("event") if isinstance(item, dict) else item.event)
        for item in parsed
    ]
    assert "token" in event_names
    assert "citation" not in event_names
    assert "done" in event_names

    done_payloads: list[dict[str, Any]] = []
    for item in parsed:
        if isinstance(item, tuple):
            ev_name, ev_data = str(item[0]), item[1]
        elif isinstance(item, dict):
            ev_name, ev_data = str(item.get("event", "")), item.get("data", {})
        else:
            ev_name, ev_data = str(getattr(item, "event", "")), getattr(item, "data", {})
        if ev_name == "done":
            assert isinstance(ev_data, dict)
            done_payloads.append(ev_data)

    assert len(done_payloads) == 1
    done_data = done_payloads[0]
    assert done_data["abstained"] is False
    assert "citations_json" not in done_data["answer"]
    assert len(done_data["citations"]) == 1
    assert done_data["citations"][0]["chunk_id"] == "acme-v2-chunk-1"
    assert done_data["citations"][0]["doc_id"] == "acme-refund-v2"

    cli_help = subprocess.run(
        [sys.executable, "-m", "app.sse_client", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert cli_help.returncode == 0
    for flag in ("--url", "--tenant", "--session", "--query"):
        assert flag in cli_help.stdout


async def test_session_history_persists_grounded_citations_for_rag_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After grounded POST /chat (mode='rag' JSON), GET /sessions/{id} returns metadata['citations']."""
    chunk_1 = _acme_refund_chunk()
    chunk_2 = RetrievalResult(
        chunk_id="acme-v2-chunk-2",
        doc_id="acme-refund-v2",
        tenant_id="acme",
        section="Compute Cap",
        version="2.0",
        effective_date="2026-06-01",
        status="active",
        content="Compute usage must be <= 100 compute hours.",
        score=0.91,
    )
    _patch_runtime_dependencies(
        monkeypatch,
        retrieval_map={"acme": [chunk_1, chunk_2], "globex": []},
        llm_parsed=GroundedAnswerOutput(
            answer="Compute usage must be at most 100 compute hours.",
            sufficient_context=True,
            cited_chunk_ids=["acme-v2-chunk-2"],
        ),
    )
    app = create_app()

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        json_chat = await client.post(
            "/chat",
            headers={"X-Tenant-ID": "acme"},
            json={
                "query": "What is the compute cap?",
                "session_id": "persist-rag-json",
                "mode": "rag",
            },
        )
        assert json_chat.status_code == 200
        chat_body = json_chat.json()
        assert chat_body["abstained"] is False
        assert [c["chunk_id"] for c in chat_body["citations"]] == ["acme-v2-chunk-2"]

        json_hist = await client.get("/sessions/persist-rag-json", headers={"X-Tenant-ID": "acme"})
        assert json_hist.status_code == 200
        msgs = json_hist.json()["messages"]
        assert len(msgs) == 2
        assert msgs[0]["role"] == "user" and not msgs[0]["metadata"].get("citations")
        assert msgs[1]["role"] == "assistant"
        cites = msgs[1]["metadata"]["citations"]
        assert isinstance(cites, list) and len(cites) == 1
        assert cites[0]["doc_id"] == "acme-refund-v2"
        assert cites[0]["chunk_id"] == "acme-v2-chunk-2"
        assert cites[0]["section"] == "Compute Cap"
        assert cites[0]["version"] == "2.0"

        # Cross-tenant session isolation remains strict.
        foreign_hist = await client.get(
            "/sessions/persist-rag-json", headers={"X-Tenant-ID": "globex"}
        )
        assert foreign_hist.status_code == 200
        assert foreign_hist.json()["messages"] == []

        # Abstained empty-context turn leaves assistant metadata['citations'] unset/empty.
        abstain_chat = await client.post(
            "/chat",
            headers={"X-Tenant-ID": "globex"},
            json={
                "query": "What is Globex policy?",
                "session_id": "abstain-rag-hist",
                "mode": "rag",
            },
        )
        assert abstain_chat.status_code == 200
        assert abstain_chat.json()["abstained"] is True
        abstain_hist = await client.get(
            "/sessions/abstain-rag-hist", headers={"X-Tenant-ID": "globex"}
        )
        assert abstain_hist.status_code == 200
        abs_msgs = abstain_hist.json()["messages"]
        assert len(abs_msgs) == 2
        assert not abs_msgs[1]["metadata"].get("citations")


async def test_session_history_persists_grounded_citations_for_rag_sse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After grounded POST /chat (mode='rag' SSE), GET /sessions/{id} returns metadata['citations']."""
    chunk_1 = _acme_refund_chunk()
    chunk_2 = RetrievalResult(
        chunk_id="acme-v2-chunk-2",
        doc_id="acme-refund-v2",
        tenant_id="acme",
        section="Compute Cap",
        version="2.0",
        effective_date="2026-06-01",
        status="active",
        content="Compute usage must be <= 100 compute hours.",
        score=0.91,
    )
    _patch_runtime_dependencies(
        monkeypatch,
        retrieval_map={"acme": [chunk_1, chunk_2], "globex": []},
        llm_stream_tokens=[
            "Compute usage must be ",
            "<= 100 compute hours.",
            '\n<citations_json>{"cited_chunk_ids": ["acme-v2-chunk-2"]}</citations_json>',
        ],
    )
    app = create_app()

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        async with client.stream(
            "POST",
            "/chat",
            headers={"X-Tenant-ID": "acme"},
            json={
                "query": "What is the compute cap?",
                "session_id": "persist-rag-sse",
                "mode": "rag",
                "stream": True,
            },
        ) as sse_resp:
            assert sse_resp.status_code == 200
            _ = [line async for line in sse_resp.aiter_lines()]

        sse_hist = await client.get("/sessions/persist-rag-sse", headers={"X-Tenant-ID": "acme"})
        assert sse_hist.status_code == 200
        sse_msgs = sse_hist.json()["messages"]
        assert len(sse_msgs) == 2
        assert sse_msgs[0]["role"] == "user" and not sse_msgs[0]["metadata"].get("citations")
        assert sse_msgs[1]["role"] == "assistant"
        sse_cites = sse_msgs[1]["metadata"]["citations"]
        assert isinstance(sse_cites, list) and len(sse_cites) == 1
        assert sse_cites[0]["doc_id"] == "acme-refund-v2"
        assert sse_cites[0]["chunk_id"] == "acme-v2-chunk-2"
        assert sse_cites[0]["section"] == "Compute Cap"
        assert sse_cites[0]["version"] == "2.0"


class _AgentSessionCiteLLM(LLMProviderManager):
    """Scripted LLM returning a kb_only plan and grounded cited_chunk_ids."""

    def __init__(self) -> None:
        super().__init__(provider=DummyLLMProvider())

    async def complete(
        self,
        messages: list[ChatMessage],
        *,
        response_schema: type[BaseModel] | None = None,
        **_: Any,
    ) -> LLMResponse:
        del messages
        if response_schema is ExecutionPlan:
            parsed: BaseModel = ExecutionPlan(
                intent="kb_only",
                steps=[
                    PlanStep(step_id=1, action="retrieve_kb", kb_query="compute cap"),
                    PlanStep(step_id=2, action="synthesize"),
                ],
            )
        else:
            parsed = GroundedAnswerOutput(
                answer="Acme allows up to 100 compute hours.",
                sufficient_context=True,
                cited_chunk_ids=["acme-v2-chunk-2"],
            )
        return LLMResponse(
            content=parsed.model_dump_json(),
            model="gemini-3.5-flash-lite",
            provider="google",
            usage=LLMUsage(prompt_tokens=60, completion_tokens=20, total_tokens=80),
            latency_ms=2.0,
            parsed=parsed,
        )


async def test_agent_chat_persists_citations_in_session_history_and_web_ui_renders_history() -> (
    None
):
    """Grounded mode='agent' /chat persists metadata['citations'] on GET /sessions/{id} and app.js reads it."""
    memory = SessionMemoryManager(store=InMemorySessionStore())
    retrieval, _ = make_retrieval_service(
        [
            make_sample_chunk(chunk_id="acme-v2-chunk-1", doc_id="acme-refund-v2"),
            make_sample_chunk(
                chunk_id="acme-v2-chunk-2",
                doc_id="acme-refund-v2",
                section="Compute Cap",
                content="Compute usage must be <= 100 compute hours.",
            ),
        ]
    )
    llm = _AgentSessionCiteLLM()
    mcp_client, _ = make_mcp_client()
    approval_store = InMemoryApprovalStore()
    approval_service = ApprovalService(
        store=approval_store, mcp_client=mcp_client, memory_manager=memory
    )
    runtime = AgentRuntime(
        retrieval_service=retrieval,
        mcp_client=mcp_client,
        llm_service=llm,
        memory_manager=memory,
    )
    app = create_app(
        overrides=RuntimeOverrides(
            memory_manager=memory,
            retrieval_service=retrieval,
            llm_service=llm,
            mcp_client=mcp_client,
            approval_store=approval_store,
            approval_service=approval_service,
            agent_runtime=runtime,
        )
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        chat = await client.post(
            "/chat",
            headers={"X-Tenant-ID": "acme"},
            json={
                "query": "What is the compute limit?",
                "session_id": "persist-agent-sess",
                "mode": "agent",
            },
        )
        assert chat.status_code == 200
        chat_body = chat.json()
        assert chat_body["abstained"] is False
        assert [c["chunk_id"] for c in chat_body["citations"]] == ["acme-v2-chunk-2"]

        history = await client.get("/sessions/persist-agent-sess", headers={"X-Tenant-ID": "acme"})
        assert history.status_code == 200
        msgs = history.json()["messages"]
        assert len(msgs) == 2
        assert msgs[0]["role"] == "user" and not msgs[0]["metadata"].get("citations")
        assert msgs[1]["role"] == "assistant"
        cites = msgs[1]["metadata"]["citations"]
        assert isinstance(cites, list) and len(cites) == 1
        assert cites[0]["doc_id"] == "acme-refund-v2"
        assert cites[0]["chunk_id"] == "acme-v2-chunk-2"
        assert cites[0]["section"] == "Compute Cap"
        assert cites[0]["version"] == "2.0"

        js_resp = await client.get("/static/app.js")
        assert js_resp.status_code == 200
        app_js = js_resp.text
        assert "/sessions/" in app_js
        assert "citations" in app_js
        assert "metadata" in app_js
        assert (
            re.search(r"(?:metadata[\s\S]{0,200}citations|citations[\s\S]{0,120}metadata)", app_js)
            is not None
        )
