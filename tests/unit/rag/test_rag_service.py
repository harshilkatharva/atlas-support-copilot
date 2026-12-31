"""Blind specification tests for rag.service (RAGChatService) and rag.models (GroundedAnswerOutput)."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Sequence
from typing import Any

import pytest
from pydantic import BaseModel

from app.schemas import ChatResponse
from gateway.llm.manager import LLMProviderManager
from gateway.llm.models import ChatMessage, LLMResponse, LLMUsage
from gateway.observability import ObservabilityEvent
from memory.in_memory_store import InMemorySessionStore
from memory.manager import SessionMemoryManager
from rag.models import GroundedAnswerOutput
from rag.service import RAGChatService
from retrieval.models import DocumentChunk, RetrievalQuery, RetrievalResponse, RetrievalResult
from retrieval.protocol import VectorStoreAdapter
from retrieval.service import RetrievalService


class _NoopEmbeddingService:
    dimensions: int = 768

    async def embed_query(self, query: str, *, provider: str | None = None) -> list[float]:
        del query, provider
        return [1.0] + [0.0] * 767


class _InMemoryRetrievalStore:
    """Minimal VectorStoreAdapter serving tenant-scoped chunks for RAGChatService unit tests."""

    def __init__(
        self,
        results_by_tenant: dict[str, list[RetrievalResult]],
        dimensions: int = 768,
    ) -> None:
        self._results = results_by_tenant
        self.dimensions = dimensions

    async def initialize_schema(self) -> None:
        return None

    async def get_document_hash(self, tenant_id: str, doc_id: str) -> str | None:
        del tenant_id, doc_id
        return None

    async def upsert_document_and_chunks(
        self, doc_meta: dict[str, Any], chunks: list[DocumentChunk]
    ) -> int:
        del doc_meta, chunks
        return 0

    async def search_vector(
        self,
        tenant_id: str,
        query_vector: Sequence[float],
        top_k: int = 5,
        *,
        include_superseded: bool = False,
        doc_type: str | None = None,
    ) -> list[RetrievalResult]:
        del query_vector, include_superseded, doc_type
        return list(self._results.get(tenant_id, []))[:top_k]

    async def search_keyword(
        self,
        tenant_id: str,
        query: str,
        top_k: int = 5,
        *,
        include_superseded: bool = False,
        doc_type: str | None = None,
    ) -> list[RetrievalResult]:
        del query, include_superseded, doc_type
        return list(self._results.get(tenant_id, []))[:top_k]


class _DummyProvider:
    @property
    def provider_name(self) -> str:
        return "fake"

    @property
    def default_model(self) -> str:
        return "fake-chat"

    async def complete(
        self,
        messages: list[ChatMessage],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        response_schema: type[BaseModel] | None = None,
    ) -> LLMResponse:
        del messages, model, temperature, max_tokens, response_schema
        return LLMResponse(
            content="",
            model="fake-chat",
            provider="fake",
            usage=LLMUsage(prompt_tokens=0, completion_tokens=0, total_tokens=0),
            latency_ms=0.0,
        )

    async def stream(
        self,
        messages: list[ChatMessage],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> AsyncIterator[str]:
        del messages, model, temperature, max_tokens
        if False:
            yield ""


class _StubLLMService(LLMProviderManager):
    """LLMProviderManager stub returning a preconfigured LLMResponse (structured or plain text)."""

    def __init__(
        self,
        response: LLMResponse,
        *,
        stream_tokens: list[str] | None = None,
    ) -> None:
        super().__init__(provider=_DummyProvider())
        self._response = response
        self._stream_tokens = stream_tokens or []
        self.calls: list[dict[str, Any]] = []

    async def complete(
        self,
        messages: list[ChatMessage],
        *,
        provider: str | None = None,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        response_schema: type[BaseModel] | None = None,
    ) -> LLMResponse:
        self.calls.append(
            {
                "messages": list(messages),
                "provider": provider,
                "model": model,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "response_schema": response_schema,
            }
        )
        return self._response

    async def stream(
        self,
        messages: list[ChatMessage],
        *,
        provider: str | None = None,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> AsyncIterator[str]:
        del provider, model, temperature, max_tokens
        self.calls.append({"messages": list(messages), "stream": True})
        for tok in self._stream_tokens:
            yield tok


def _sample_acme_result() -> RetrievalResult:
    return RetrievalResult(
        chunk_id="acme-v2-chunk-1",
        doc_id="acme-refund-v2",
        tenant_id="acme",
        section="Eligibility",
        version="2.0",
        effective_date="2026-06-01",
        status="active",
        content="Active refund window is 14 calendar days and <= 100 compute hours.",
        score=0.95,
    )


def _make_retrieval_service(
    results_by_tenant: dict[str, list[RetrievalResult]],
) -> RetrievalService:
    store: VectorStoreAdapter = _InMemoryRetrievalStore(results_by_tenant)
    embedder: Any = _NoopEmbeddingService()
    return RetrievalService(
        store=store,
        embedding_service=embedder,
        reranker=None,
        enable_reranking=False,
    )


def test_grounded_answer_output_model_defaults() -> None:
    """GroundedAnswerOutput validates defaults for sufficient_context, cited_chunk_ids, and pinning."""
    out = GroundedAnswerOutput(answer="Eligible within 14 days.")
    assert out.sufficient_context is True
    assert out.cited_chunk_ids == []
    assert out.pin_user_message is False
    assert out.pin_reason == ""

    pinned = GroundedAnswerOutput(
        answer="Goal noted.",
        sufficient_context=True,
        cited_chunk_ids=["acme-v2-chunk-1"],
        pin_user_message=True,
        pin_reason="user_goal",
    )
    assert pinned.cited_chunk_ids == ["acme-v2-chunk-1"]
    assert pinned.pin_user_message is True
    assert pinned.pin_reason == "user_goal"


async def test_rag_service_goal_pinning_sets_response_and_persists_pinned_user_message() -> None:
    """When LLM returns GroundedAnswerOutput with pin_user_message=True, RAGChatService pins the user turn."""
    parsed_output = GroundedAnswerOutput(
        answer="Your Pro Monthly refund goal is eligible within 14 calendar days [acme-refund-v2].",
        sufficient_context=True,
        pin_user_message=True,
        pin_reason="user_goal",
    )
    llm_response = LLMResponse(
        content=parsed_output.model_dump_json(),
        model="gemini-3.5-flash-lite",
        provider="google",
        usage=LLMUsage(prompt_tokens=100, completion_tokens=30, total_tokens=130, cost_usd=0.0001),
        latency_ms=8.0,
        parsed=parsed_output,
    )
    llm = _StubLLMService(llm_response)
    memory = SessionMemoryManager(store=InMemorySessionStore())
    retrieval = _make_retrieval_service({"acme": [_sample_acme_result()]})
    rag = RAGChatService(
        retrieval_service=retrieval,
        llm_service=llm,
        memory_manager=memory,
    )

    resp = await rag.answer(
        tenant_id="acme",
        session_id="goal-sess",
        query="Remember my goal: I only want a refund if my usage is under 100 compute hours.",
    )
    assert isinstance(resp, ChatResponse)
    assert resp.abstained is False
    assert resp.user_pinned is True
    assert resp.pin_reason == "user_goal"
    assert len(resp.citations) == 1
    assert resp.citations[0].doc_id == "acme-refund-v2"

    state = await memory.get_context("acme", "goal-sess")
    assert len(state.messages) == 2
    assert state.messages[0].role == "user"
    assert state.messages[0].pinned is True
    assert state.messages[1].role == "assistant"
    assert state.messages[1].pinned is False


async def test_rag_service_abstains_on_insufficient_structured_output_and_empty_retrieval() -> None:
    """RAGChatService abstains cleanly on sufficient_context=False and on empty retrieval without LLM call."""
    insufficient_parsed = GroundedAnswerOutput(
        answer="The Acme knowledge base does not specify Martian datacenter SLA credits.",
        sufficient_context=False,
        pin_user_message=False,
        pin_reason="",
    )
    llm = _StubLLMService(
        LLMResponse(
            content=insufficient_parsed.model_dump_json(),
            model="gemini-3.5-flash-lite",
            provider="google",
            usage=LLMUsage(prompt_tokens=60, completion_tokens=20, total_tokens=80),
            latency_ms=5.0,
            parsed=insufficient_parsed,
        )
    )
    memory = SessionMemoryManager(store=InMemorySessionStore())
    retrieval = _make_retrieval_service({"acme": [_sample_acme_result()], "globex": []})
    rag = RAGChatService(retrieval_service=retrieval, llm_service=llm, memory_manager=memory)

    unsup_resp = await rag.answer(
        tenant_id="acme",
        session_id="abs-1",
        query="What is the SLA credit for Mars orbit?",
    )
    assert unsup_resp.abstained is True
    assert unsup_resp.citations == []
    assert unsup_resp.user_pinned is False
    assert len(llm.calls) == 1

    # Empty retrieval results -> skips LLM call completely.
    empty_resp = await rag.answer(
        tenant_id="globex",
        session_id="abs-2",
        query="Any globex policy?",
    )
    assert empty_resp.abstained is True
    assert empty_resp.citations == []
    assert len(llm.calls) == 1


async def test_rag_service_supports_plain_text_llm_responses_seamlessly() -> None:
    """RAGChatService handles plain-text LLMResponse (parsed=None) without requiring structured JSON."""
    llm = _StubLLMService(
        LLMResponse(
            content="Acme active refund window is 14 calendar days [acme-refund-v2].",
            model="fake-chat",
            provider="fake",
            usage=LLMUsage(prompt_tokens=50, completion_tokens=15, total_tokens=65),
            latency_ms=4.0,
            parsed=None,
        )
    )
    memory = SessionMemoryManager(store=InMemorySessionStore())
    retrieval = _make_retrieval_service({"acme": [_sample_acme_result()]})
    rag = RAGChatService(retrieval_service=retrieval, llm_service=llm, memory_manager=memory)

    resp = await rag.answer(
        tenant_id="acme",
        session_id="plain-sess",
        query="What is Acme's refund window?",
    )
    assert resp.abstained is False
    assert resp.user_pinned is False
    assert "14 calendar days" in resp.answer
    assert len(resp.citations) == 1
    assert resp.citations[0].doc_id == "acme-refund-v2"


async def test_rag_service_trusts_sufficient_context_true_without_phrase_guesswork() -> None:
    """Structured sufficient_context=True is trusted even if answer text mentions 'Not mentioned'."""
    nuanced = GroundedAnswerOutput(
        answer="Not mentioned in the provided footnote, though the active SLA is 99.9%.",
        sufficient_context=True,
        pin_user_message=False,
        pin_reason="",
    )
    llm = _StubLLMService(
        LLMResponse(
            content=nuanced.model_dump_json(),
            model="gemini-3.5-flash-lite",
            provider="google",
            usage=LLMUsage(prompt_tokens=65, completion_tokens=20, total_tokens=85),
            latency_ms=4.0,
            parsed=nuanced,
        )
    )
    memory = SessionMemoryManager(store=InMemorySessionStore())
    retrieval = _make_retrieval_service({"acme": [_sample_acme_result()]})
    rag = RAGChatService(retrieval_service=retrieval, llm_service=llm, memory_manager=memory)

    resp = await rag.answer(
        tenant_id="acme",
        session_id="nuanced-sess",
        query="What is the active SLA and is there a footnote?",
    )
    assert resp.abstained is False
    assert "99.9%" in resp.answer
    assert len(resp.citations) == 1
    assert resp.citations[0].doc_id == "acme-refund-v2"


async def test_rag_service_insufficient_context_prefix_on_plain_text_and_stream_answer() -> None:
    """Explicit INSUFFICIENT_CONTEXT: prefix triggers abstention on plain-text fallback and stream_answer."""
    plain_llm = _StubLLMService(
        LLMResponse(
            content="INSUFFICIENT_CONTEXT: The KB does not cover Martian orbit SLAs.",
            model="fake-chat",
            provider="fake",
            usage=LLMUsage(prompt_tokens=50, completion_tokens=15, total_tokens=65),
            latency_ms=3.0,
            parsed=None,
        ),
        stream_tokens=["INSUFFICIENT_CONTEXT: ", "The KB does not cover Martian orbit SLAs."],
    )
    memory = SessionMemoryManager(store=InMemorySessionStore())
    retrieval = _make_retrieval_service({"acme": [_sample_acme_result()]})
    rag = RAGChatService(retrieval_service=retrieval, llm_service=plain_llm, memory_manager=memory)

    plain_resp = await rag.answer(
        tenant_id="acme",
        session_id="prefix-plain",
        query="Mars orbit SLA?",
    )
    assert plain_resp.abstained is True
    assert plain_resp.citations == []

    events: list[tuple[str, dict[str, Any]]] = []
    async for item in rag.stream_answer(
        tenant_id="acme",
        session_id="prefix-stream",
        query="Mars orbit SLA?",
    ):
        if isinstance(item, tuple):
            events.append((str(item[0]), dict(item[1])))
        elif isinstance(item, dict):
            events.append((str(item.get("event", "")), dict(item.get("data", {}))))
        else:
            events.append((str(getattr(item, "event", "")), dict(getattr(item, "data", {}))))

    done_events = [data for name, data in events if name == "done"]
    assert len(done_events) == 1
    assert done_events[0]["abstained"] is True
    assert done_events[0]["citations"] == []


async def test_rag_service_cited_chunk_ids_selects_exact_two_of_five_and_ignores_unknown() -> None:
    """Option A: GroundedAnswerOutput.cited_chunk_ids selects only matched retrieved chunks; empty falls back."""
    five_chunks = [
        RetrievalResult(
            chunk_id=f"acme-c-{idx}",
            doc_id=f"acme-doc-{idx}",
            tenant_id="acme",
            section=f"Section {idx}",
            version="2.0",
            effective_date="2026-06-01",
            status="active",
            content=f"Acme policy rule {idx}.",
            score=0.95 - (idx * 0.05),
        )
        for idx in range(1, 6)
    ]

    # 5 retrieved chunks -> LLM cites 2 real chunk_ids + 1 hallucinated ID -> only the 2 matched chunks returned.
    selective_output = GroundedAnswerOutput(
        answer="Acme refunds apply within 14 calendar days for Pro plans with at most 100 compute hours.",
        sufficient_context=True,
        cited_chunk_ids=["acme-c-2", "hallucinated-chunk-999", "acme-c-4"],
    )
    llm_selective = _StubLLMService(
        LLMResponse(
            content=selective_output.model_dump_json(),
            model="gemini-3.5-flash-lite",
            provider="google",
            usage=LLMUsage(prompt_tokens=120, completion_tokens=30, total_tokens=150),
            latency_ms=6.0,
            parsed=selective_output,
        )
    )
    memory = SessionMemoryManager(store=InMemorySessionStore())
    retrieval = _make_retrieval_service({"acme": five_chunks})
    rag_selective = RAGChatService(
        retrieval_service=retrieval,
        llm_service=llm_selective,
        memory_manager=memory,
    )

    resp = await rag_selective.answer(
        tenant_id="acme",
        session_id="opt-a-selective",
        query="What are the Pro plan refund rules?",
    )
    assert resp.abstained is False
    assert [c.chunk_id for c in resp.citations] == ["acme-c-2", "acme-c-4"]
    assert [c.doc_id for c in resp.citations] == ["acme-doc-2", "acme-doc-4"]
    assert [c.section for c in resp.citations] == ["Section 2", "Section 4"]

    # Empty cited_chunk_ids with sufficient_context=True -> Option A fallback (doc_id match -> retrieved[:3]).
    fallback_output = GroundedAnswerOutput(
        answer="Acme policy details from acme-doc-5.",
        sufficient_context=True,
        cited_chunk_ids=[],
    )
    llm_fallback = _StubLLMService(
        LLMResponse(
            content=fallback_output.model_dump_json(),
            model="gemini-3.5-flash-lite",
            provider="google",
            usage=LLMUsage(prompt_tokens=110, completion_tokens=20, total_tokens=130),
            latency_ms=5.0,
            parsed=fallback_output,
        )
    )
    rag_fallback = RAGChatService(
        retrieval_service=retrieval,
        llm_service=llm_fallback,
        memory_manager=memory,
    )
    fb_resp = await rag_fallback.answer(
        tenant_id="acme",
        session_id="opt-a-fallback",
        query="Tell me about acme-doc-5.",
    )
    assert fb_resp.abstained is False
    assert 1 <= len(fb_resp.citations) <= 3

    # sufficient_context=False with cited_chunk_ids=[] returns citations=[] (no fallback to retrieved[:3]).
    abstain_no_ids = GroundedAnswerOutput(
        answer="The knowledge base does not cover this topic.",
        sufficient_context=False,
        cited_chunk_ids=[],
    )
    rag_abstain = RAGChatService(
        retrieval_service=retrieval,
        llm_service=_StubLLMService(
            LLMResponse(
                content=abstain_no_ids.model_dump_json(),
                model="gemini-3.5-flash-lite",
                provider="google",
                usage=LLMUsage(prompt_tokens=90, completion_tokens=15, total_tokens=105),
                latency_ms=4.0,
                parsed=abstain_no_ids,
            )
        ),
        memory_manager=memory,
    )
    abs_resp = await rag_abstain.answer(
        tenant_id="acme",
        session_id="opt-a-abstain",
        query="Unsupported topic?",
    )
    assert abs_resp.abstained is True
    assert abs_resp.citations == []


async def test_rag_service_stream_answer_strips_split_citations_json_and_emits_done_only_citations() -> (
    None
):
    """stream_answer strips chunk-split <citations_json> trailers from tokens and emits citations only in done."""
    retrieved = [
        RetrievalResult(
            chunk_id=f"acme-s-{idx}",
            doc_id=f"acme-stream-doc-{idx}",
            tenant_id="acme",
            section=f"Stream Sec {idx}",
            version="2.0",
            effective_date="2026-06-01",
            status="active",
            content=f"Streamed evidence {idx}.",
            score=0.95 - (idx * 0.05),
        )
        for idx in range(1, 4)
    ]

    llm = _StubLLMService(
        LLMResponse(
            content="",
            model="fake-chat",
            provider="fake",
            usage=LLMUsage(prompt_tokens=50, completion_tokens=20, total_tokens=70),
            latency_ms=3.0,
        ),
        stream_tokens=[
            "Acme refund window is ",
            "14 calendar days.",
            "\n<cit",
            'ations_json>{"cited_chunk_ids": ["acme-s-2", "unknown-chunk"]}',
            "</citations_json>",
        ],
    )
    memory = SessionMemoryManager(store=InMemorySessionStore())
    retrieval = _make_retrieval_service({"acme": retrieved})
    rag = RAGChatService(retrieval_service=retrieval, llm_service=llm, memory_manager=memory)

    events: list[tuple[str, dict[str, Any]]] = []
    async for item in rag.stream_answer(
        tenant_id="acme",
        session_id="stream-cite-sess",
        query="What is Acme's refund window?",
    ):
        if isinstance(item, tuple):
            events.append((str(item[0]), dict(item[1])))
        elif isinstance(item, dict):
            events.append((str(item.get("event", "")), dict(item.get("data", {}))))
        else:
            events.append((str(getattr(item, "event", "")), dict(getattr(item, "data", {}))))

    event_names = [name for name, _ in events]
    assert "citation" not in event_names
    assert "token" in event_names
    assert "done" in event_names

    token_deltas = "".join(data.get("delta", "") for name, data in events if name == "token")
    assert "14 calendar days." in token_deltas
    assert "<cit" not in token_deltas
    assert "citations_json" not in token_deltas
    assert "unknown-chunk" not in token_deltas

    done_events = [data for name, data in events if name == "done"]
    assert len(done_events) == 1
    done = done_events[0]
    assert done["abstained"] is False
    assert "citations_json" not in done["answer"]
    assert "14 calendar days." in done["answer"]
    assert [c["chunk_id"] for c in done["citations"]] == ["acme-s-2"]
    assert done["citations"][0]["doc_id"] == "acme-stream-doc-2"


async def test_rag_service_abstained_with_cited_chunk_ids_preserves_partial_citations() -> None:
    """When abstained=True but cited_chunk_ids is non-empty, both answer() and stream_answer() preserve those exact citations."""
    retrieved = [
        RetrievalResult(
            chunk_id=f"acme-p-{idx}",
            doc_id=f"acme-partial-doc-{idx}",
            tenant_id="acme",
            section=f"Partial Sec {idx}",
            version="2.0",
            effective_date="2026-06-01",
            status="active",
            content=f"Partial policy rule {idx}.",
            score=0.95 - (idx * 0.05),
        )
        for idx in range(1, 4)
    ]

    partial_abstain = GroundedAnswerOutput(
        answer=(
            "Acme Pro plans allow refunds within 14 calendar days, but the KB does not specify "
            "enterprise custom hardware buyout terms."
        ),
        sufficient_context=False,
        cited_chunk_ids=["acme-p-2", "nonexistent-chunk"],
    )
    llm = _StubLLMService(
        LLMResponse(
            content=partial_abstain.model_dump_json(),
            model="gemini-3.5-flash-lite",
            provider="google",
            usage=LLMUsage(prompt_tokens=95, completion_tokens=25, total_tokens=120),
            latency_ms=4.0,
            parsed=partial_abstain,
        ),
        stream_tokens=[
            "INSUFFICIENT_CONTEXT: ",
            "Acme Pro allows 14 calendar days, but custom buyout terms are undocumented.",
            '\n<citations_json>{"cited_chunk_ids": ["acme-p-2", "nonexistent-chunk"]}</citations_json>',
        ],
    )
    memory = SessionMemoryManager(store=InMemorySessionStore())
    retrieval = _make_retrieval_service({"acme": retrieved})
    rag = RAGChatService(retrieval_service=retrieval, llm_service=llm, memory_manager=memory)

    resp = await rag.answer(
        tenant_id="acme",
        session_id="partial-abstain-ans",
        query="What is the Pro refund window and custom hardware buyout policy?",
    )
    assert resp.abstained is True
    assert [c.chunk_id for c in resp.citations] == ["acme-p-2"]
    assert resp.citations[0].doc_id == "acme-partial-doc-2"

    events: list[tuple[str, dict[str, Any]]] = []
    async for item in rag.stream_answer(
        tenant_id="acme",
        session_id="partial-abstain-stream",
        query="What is the Pro refund window and custom hardware buyout policy?",
    ):
        if isinstance(item, tuple):
            events.append((str(item[0]), dict(item[1])))
        elif isinstance(item, dict):
            events.append((str(item.get("event", "")), dict(item.get("data", {}))))
        else:
            events.append((str(getattr(item, "event", "")), dict(getattr(item, "data", {}))))

    done_events = [data for name, data in events if name == "done"]
    assert len(done_events) == 1
    done = done_events[0]
    assert done["abstained"] is True
    assert "citations_json" not in done["answer"]
    assert [c["chunk_id"] for c in done["citations"]] == ["acme-p-2"]
    assert done["citations"][0]["doc_id"] == "acme-partial-doc-2"


async def test_rag_service_stream_answer_emits_chat_start_and_success_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """RAGChatService.stream_answer logs CHAT_REQUEST_START and CHAT_REQUEST_SUCCESS with stream=True."""
    llm = _StubLLMService(
        LLMResponse(
            content="",
            model="fake-chat",
            provider="fake",
            usage=LLMUsage(prompt_tokens=40, completion_tokens=15, total_tokens=55),
            latency_ms=2.0,
        ),
        stream_tokens=[
            "Acme refund window is 14 days.",
            '\n<citations_json>{"cited_chunk_ids": ["acme-v2-chunk-1"]}</citations_json>',
        ],
    )
    memory = SessionMemoryManager(store=InMemorySessionStore())
    retrieval = _make_retrieval_service({"acme": [_sample_acme_result()]})
    rag = RAGChatService(retrieval_service=retrieval, llm_service=llm, memory_manager=memory)

    with caplog.at_level(logging.INFO):
        async for _ in rag.stream_answer(
            tenant_id="acme",
            session_id="log-stream-sess",
            query="What is Acme's refund window?",
        ):
            pass

    start_ev = ObservabilityEvent.CHAT_REQUEST_START
    success_ev = ObservabilityEvent.CHAT_REQUEST_SUCCESS
    start_logs = [
        rec
        for rec in caplog.records
        if getattr(rec, "event", None) in {start_ev, getattr(start_ev, "value", None)}
    ]
    success_logs = [
        rec
        for rec in caplog.records
        if getattr(rec, "event", None) in {success_ev, getattr(success_ev, "value", None)}
    ]
    assert len(start_logs) == 1
    assert getattr(start_logs[0], "tenant_id", None) == "acme"
    assert getattr(start_logs[0], "session_id", None) == "log-stream-sess"
    assert getattr(start_logs[0], "stream", None) is True

    assert len(success_logs) == 1
    rec = success_logs[0]
    assert getattr(rec, "tenant_id", None) == "acme"
    assert getattr(rec, "session_id", None) == "log-stream-sess"
    assert getattr(rec, "stream", None) is True
    assert getattr(rec, "abstained", None) is False
    assert getattr(rec, "citation_count", None) == 1
    assert getattr(rec, "latency_ms", -1.0) >= 0.0


async def test_rag_service_redacts_query_secrets_and_pii_on_empty_retrieval_abstention() -> None:
    """Empty-context abstention in answer() and stream_answer() redacts secrets/PII before SessionMemoryManager persistence."""
    raw_secret = "sk-proj-abc1234567890secretvalue99"
    raw_ssn = "123-45-6789"
    query = f"What is the Mars SLA for API key {raw_secret} and SSN {raw_ssn}?"

    llm = _StubLLMService(
        LLMResponse(
            content="",
            model="fake-chat",
            provider="fake",
            usage=LLMUsage(prompt_tokens=0, completion_tokens=0, total_tokens=0),
            latency_ms=0.0,
        )
    )
    memory = SessionMemoryManager(store=InMemorySessionStore())
    retrieval = _make_retrieval_service({"acme": []})
    rag = RAGChatService(retrieval_service=retrieval, llm_service=llm, memory_manager=memory)

    ans_resp = await rag.answer(
        tenant_id="acme",
        session_id="abs-empty-redact-ans",
        query=query,
    )
    assert ans_resp.abstained is True
    assert ans_resp.citations == []
    assert raw_secret not in ans_resp.answer
    assert raw_ssn not in ans_resp.answer

    ans_state = await memory.get_context("acme", "abs-empty-redact-ans")
    assert len(ans_state.messages) == 2
    assert all(raw_secret not in m.content and raw_ssn not in m.content for m in ans_state.messages)
    ans_user = next(m for m in ans_state.messages if m.role == "user")
    assert "[REDACTED_SECRET]" in ans_user.content
    assert "[REDACTED_PII]" in ans_user.content

    events: list[tuple[str, dict[str, Any]]] = []
    async for item in rag.stream_answer(
        tenant_id="acme",
        session_id="abs-empty-redact-stream",
        query=query,
    ):
        if isinstance(item, tuple):
            events.append((str(item[0]), dict(item[1])))
        elif isinstance(item, dict):
            events.append((str(item.get("event", "")), dict(item.get("data", {}))))
        else:
            events.append((str(getattr(item, "event", "")), dict(getattr(item, "data", {}))))

    done_events = [data for name, data in events if name == "done"]
    assert len(done_events) == 1
    assert done_events[0]["abstained"] is True
    assert done_events[0]["citations"] == []

    stream_state = await memory.get_context("acme", "abs-empty-redact-stream")
    assert len(stream_state.messages) == 2
    assert all(
        raw_secret not in m.content and raw_ssn not in m.content for m in stream_state.messages
    )
    stream_user = next(m for m in stream_state.messages if m.role == "user")
    assert "[REDACTED_SECRET]" in stream_user.content
    assert "[REDACTED_PII]" in stream_user.content


async def test_rag_service_redacts_query_secrets_and_pii_on_insufficient_context_abstention() -> (
    None
):
    """Insufficient-context abstention in answer() and stream_answer() redacts secrets/PII before persistence."""
    raw_secret = "sk-proj-abc1234567890secretvalue99"
    raw_ssn = "123-45-6789"
    query = f"Can you apply key {raw_secret} and SSN {raw_ssn} to Martian hardware buyouts?"

    abstain_parsed = GroundedAnswerOutput(
        answer=f"The KB lacks Martian buyout terms for {raw_secret} or SSN {raw_ssn}.",
        sufficient_context=False,
        cited_chunk_ids=[],
    )
    llm = _StubLLMService(
        LLMResponse(
            content=abstain_parsed.model_dump_json(),
            model="gemini-3.5-flash-lite",
            provider="google",
            usage=LLMUsage(prompt_tokens=80, completion_tokens=20, total_tokens=100),
            latency_ms=4.0,
            parsed=abstain_parsed,
        ),
        stream_tokens=[
            "INSUFFICIENT_CONTEXT: ",
            f"The KB lacks Martian buyout terms for {raw_secret} and {raw_ssn}.",
        ],
    )
    memory = SessionMemoryManager(store=InMemorySessionStore())
    retrieval = _make_retrieval_service({"acme": [_sample_acme_result()]})
    rag = RAGChatService(retrieval_service=retrieval, llm_service=llm, memory_manager=memory)

    ans_resp = await rag.answer(
        tenant_id="acme",
        session_id="abs-insuff-redact-ans",
        query=query,
    )
    assert ans_resp.abstained is True
    assert raw_secret not in ans_resp.answer
    assert raw_ssn not in ans_resp.answer

    ans_state = await memory.get_context("acme", "abs-insuff-redact-ans")
    assert len(ans_state.messages) == 2
    assert all(raw_secret not in m.content and raw_ssn not in m.content for m in ans_state.messages)
    ans_user = next(m for m in ans_state.messages if m.role == "user")
    ans_asst = next(m for m in ans_state.messages if m.role == "assistant")
    assert "[REDACTED_SECRET]" in ans_user.content and "[REDACTED_PII]" in ans_user.content
    assert "[REDACTED_SECRET]" in ans_asst.content and "[REDACTED_PII]" in ans_asst.content

    events: list[tuple[str, dict[str, Any]]] = []
    async for item in rag.stream_answer(
        tenant_id="acme",
        session_id="abs-insuff-redact-stream",
        query=query,
    ):
        if isinstance(item, tuple):
            events.append((str(item[0]), dict(item[1])))
        elif isinstance(item, dict):
            events.append((str(item.get("event", "")), dict(item.get("data", {}))))
        else:
            events.append((str(getattr(item, "event", "")), dict(getattr(item, "data", {}))))

    done_events = [data for name, data in events if name == "done"]
    assert len(done_events) == 1
    assert done_events[0]["abstained"] is True
    assert raw_secret not in done_events[0]["answer"]
    assert raw_ssn not in done_events[0]["answer"]

    stream_state = await memory.get_context("acme", "abs-insuff-redact-stream")
    assert len(stream_state.messages) == 2
    assert all(
        raw_secret not in m.content and raw_ssn not in m.content for m in stream_state.messages
    )
    stream_user = next(m for m in stream_state.messages if m.role == "user")
    stream_asst = next(m for m in stream_state.messages if m.role == "assistant")
    assert "[REDACTED_SECRET]" in stream_user.content and "[REDACTED_PII]" in stream_user.content
    assert "[REDACTED_SECRET]" in stream_asst.content and "[REDACTED_PII]" in stream_asst.content


async def test_rag_service_persists_grounded_citations_in_assistant_metadata() -> None:
    """Both answer() and stream_answer() persist grounded citations in assistant MemoryMessage.metadata['citations']."""
    retrieved = [
        RetrievalResult(
            chunk_id=f"acme-c-{idx}",
            doc_id=f"acme-doc-{idx}",
            tenant_id="acme",
            section=f"Section {idx}",
            version="2.0",
            effective_date="2026-06-01",
            status="active",
            content=f"Acme grounded rule {idx}.",
            score=0.95 - (idx * 0.05),
        )
        for idx in range(1, 4)
    ]
    parsed_output = GroundedAnswerOutput(
        answer="Acme refunds apply within 14 calendar days.",
        sufficient_context=True,
        cited_chunk_ids=["acme-c-2", "unknown-chunk"],
    )
    llm = _StubLLMService(
        LLMResponse(
            content=parsed_output.model_dump_json(),
            model="gemini-3.5-flash-lite",
            provider="google",
            usage=LLMUsage(prompt_tokens=90, completion_tokens=25, total_tokens=115),
            latency_ms=4.0,
            parsed=parsed_output,
        ),
        stream_tokens=[
            "Acme refunds apply ",
            "within 14 calendar days.",
            '\n<citations_json>{"cited_chunk_ids": ["acme-c-3", "acme-c-1", "bogus"]}</citations_json>',
        ],
    )
    memory = SessionMemoryManager(store=InMemorySessionStore())
    retrieval = _make_retrieval_service({"acme": retrieved})
    rag = RAGChatService(retrieval_service=retrieval, llm_service=llm, memory_manager=memory)

    ans_resp = await rag.answer(
        tenant_id="acme",
        session_id="persist-cites-ans",
        query="What is Acme's refund window?",
    )
    assert ans_resp.abstained is False
    assert [c.chunk_id for c in ans_resp.citations] == ["acme-c-2"]

    ans_state = await memory.get_context("acme", "persist-cites-ans")
    assert len(ans_state.messages) == 2
    ans_user = next(m for m in ans_state.messages if m.role == "user")
    ans_asst = next(m for m in ans_state.messages if m.role == "assistant")
    assert not ans_user.metadata.get("citations")
    ans_persisted = ans_asst.metadata.get("citations")
    assert isinstance(ans_persisted, list) and len(ans_persisted) == 1
    assert ans_persisted[0]["doc_id"] == "acme-doc-2"
    assert ans_persisted[0]["chunk_id"] == "acme-c-2"
    assert ans_persisted[0]["section"] == "Section 2"
    assert ans_persisted[0]["version"] == "2.0"

    events: list[tuple[str, dict[str, Any]]] = []
    async for item in rag.stream_answer(
        tenant_id="acme",
        session_id="persist-cites-stream",
        query="What is Acme's refund window?",
    ):
        if isinstance(item, tuple):
            events.append((str(item[0]), dict(item[1])))
        elif isinstance(item, dict):
            events.append((str(item.get("event", "")), dict(item.get("data", {}))))
        else:
            events.append((str(getattr(item, "event", "")), dict(getattr(item, "data", {}))))

    done_events = [data for name, data in events if name == "done"]
    assert len(done_events) == 1
    assert done_events[0]["abstained"] is False
    assert [c["chunk_id"] for c in done_events[0]["citations"]] == ["acme-c-3", "acme-c-1"]

    stream_state = await memory.get_context("acme", "persist-cites-stream")
    assert len(stream_state.messages) == 2
    stream_user = next(m for m in stream_state.messages if m.role == "user")
    stream_asst = next(m for m in stream_state.messages if m.role == "assistant")
    assert not stream_user.metadata.get("citations")
    stream_persisted = stream_asst.metadata.get("citations")
    assert isinstance(stream_persisted, list) and len(stream_persisted) == 2
    assert [(c["doc_id"], c["chunk_id"]) for c in stream_persisted] == [
        ("acme-doc-3", "acme-c-3"),
        ("acme-doc-1", "acme-c-1"),
    ]


async def test_rag_service_abstained_and_empty_turns_keep_metadata_citations_empty() -> None:
    """Abstained and empty-retrieval turns in answer() and stream_answer() leave metadata.get('citations') unset/empty."""
    insufficient_parsed = GroundedAnswerOutput(
        answer="The knowledge base lacks Martian datacenter SLAs.",
        sufficient_context=False,
        cited_chunk_ids=[],
    )
    llm = _StubLLMService(
        LLMResponse(
            content=insufficient_parsed.model_dump_json(),
            model="gemini-3.5-flash-lite",
            provider="google",
            usage=LLMUsage(prompt_tokens=60, completion_tokens=20, total_tokens=80),
            latency_ms=4.0,
            parsed=insufficient_parsed,
        ),
        stream_tokens=[
            "INSUFFICIENT_CONTEXT: ",
            "The knowledge base lacks Martian datacenter SLAs.",
        ],
    )
    memory = SessionMemoryManager(store=InMemorySessionStore())
    retrieval = _make_retrieval_service({"acme": [_sample_acme_result()], "globex": []})
    rag = RAGChatService(retrieval_service=retrieval, llm_service=llm, memory_manager=memory)

    # 1. Empty retrieval in answer() and stream_answer()
    empty_ans = await rag.answer(tenant_id="globex", session_id="abs-empty-ans", query="Policy?")
    assert empty_ans.abstained is True
    assert empty_ans.citations == []
    empty_ans_state = await memory.get_context("globex", "abs-empty-ans")
    empty_ans_asst = next(m for m in empty_ans_state.messages if m.role == "assistant")
    assert not empty_ans_asst.metadata.get("citations")

    async for _ in rag.stream_answer(
        tenant_id="globex",
        session_id="abs-empty-stream",
        query="Policy?",
    ):
        pass
    empty_stream_state = await memory.get_context("globex", "abs-empty-stream")
    empty_stream_asst = next(m for m in empty_stream_state.messages if m.role == "assistant")
    assert not empty_stream_asst.metadata.get("citations")

    # 2. Non-empty retrieval abstention in answer() and stream_answer()
    insuff_ans = await rag.answer(
        tenant_id="acme",
        session_id="abs-insuff-ans",
        query="Martian datacenter SLA?",
    )
    assert insuff_ans.abstained is True
    assert insuff_ans.citations == []
    insuff_ans_state = await memory.get_context("acme", "abs-insuff-ans")
    insuff_ans_asst = next(m for m in insuff_ans_state.messages if m.role == "assistant")
    assert not insuff_ans_asst.metadata.get("citations")

    async for _ in rag.stream_answer(
        tenant_id="acme",
        session_id="abs-insuff-stream",
        query="Martian datacenter SLA?",
    ):
        pass
    insuff_stream_state = await memory.get_context("acme", "abs-insuff-stream")
    insuff_stream_asst = next(m for m in insuff_stream_state.messages if m.role == "assistant")
    assert not insuff_stream_asst.metadata.get("citations")


class _DirectScoreRetrievalService(RetrievalService):
    """RetrievalService returning pre-scored RetrievalResults verbatim (preserving negative/low reranker scores)."""

    def __init__(self, results_by_tenant: dict[str, list[RetrievalResult]]) -> None:
        embedder: Any = _NoopEmbeddingService()
        super().__init__(
            store=_InMemoryRetrievalStore(results_by_tenant),
            embedding_service=embedder,
            reranker=None,
            enable_reranking=False,
        )
        self._direct_results = results_by_tenant

    async def search(self, query: RetrievalQuery) -> RetrievalResponse:
        hits = list(self._direct_results.get(query.tenant_id, []))[: query.top_k]
        return RetrievalResponse(
            tenant_id=query.tenant_id,
            query=query.query,
            results=hits,
            degraded_to_sparse=False,
            reranked=True,
        )


async def test_rag_service_filters_negative_score_and_unused_fallback_citations() -> None:
    """Negative-score and unused-chunk fallback citations are filtered while grounded/explicit citations stay."""
    memory = SessionMemoryManager(store=InMemorySessionStore())

    # (a) Negative-score chunks (-2.63, -8.70) with cited_chunk_ids=[] -> citations=[] in answer() & stream_answer().
    neg_chunks = [
        RetrievalResult(
            chunk_id="acme-neg-1",
            doc_id="acme-doc-neg-1",
            tenant_id="acme",
            section="Sec 1",
            version="2.0",
            effective_date="2026-06-01",
            status="active",
            content="Unrelated hardware diagnostics entry.",
            score=-2.63,
        ),
        RetrievalResult(
            chunk_id="acme-neg-2",
            doc_id="acme-doc-neg-2",
            tenant_id="acme",
            section="Sec 2",
            version="2.0",
            effective_date="2026-06-01",
            status="active",
            content="Unrelated billing ledger note.",
            score=-8.70,
        ),
    ]
    neg_output = GroundedAnswerOutput(
        answer="Hello! I can assist with Acme support policies.",
        sufficient_context=True,
        cited_chunk_ids=[],
    )
    neg_llm = _StubLLMService(
        LLMResponse(
            content=neg_output.model_dump_json(),
            model="gemini-3.5-flash-lite",
            provider="google",
            usage=LLMUsage(prompt_tokens=60, completion_tokens=15, total_tokens=75),
            latency_ms=3.0,
            parsed=neg_output,
        ),
        stream_tokens=[
            "Hello! I can assist with Acme support policies.",
            '\n<citations_json>{"cited_chunk_ids": []}</citations_json>',
        ],
    )
    rag_neg = RAGChatService(
        retrieval_service=_DirectScoreRetrievalService({"acme": neg_chunks}),
        llm_service=neg_llm,
        memory_manager=memory,
    )

    neg_ans = await rag_neg.answer(tenant_id="acme", session_id="neg-ans", query="Hi there")
    assert neg_ans.citations == []

    neg_done_events: list[dict[str, Any]] = []
    async for item in rag_neg.stream_answer(
        tenant_id="acme", session_id="neg-stream", query="Hi there"
    ):
        if isinstance(item, dict) and item.get("event") == "done":
            neg_done_events.append(dict(item.get("data", {})))
        elif isinstance(item, tuple) and item[0] == "done":
            neg_done_events.append(dict(item[1]))
    assert len(neg_done_events) == 1
    assert neg_done_events[0]["citations"] == []

    # (b) Positive low-score (0.12) unrelated runbook with cited_chunk_ids=[] & conversational answer -> citations=[].
    unrelated_chunk = RetrievalResult(
        chunk_id="initech-rb-c1",
        doc_id="initech-rb-billing",
        tenant_id="initech",
        section="ACH Triage",
        version="1.0",
        effective_date="2026-06-01",
        status="active",
        content="ACH settlement triage runbook",
        score=0.12,
    )
    conv_output = GroundedAnswerOutput(
        answer="Hello! How can I help you today?",
        sufficient_context=True,
        cited_chunk_ids=[],
    )
    conv_llm = _StubLLMService(
        LLMResponse(
            content=conv_output.model_dump_json(),
            model="gemini-3.5-flash-lite",
            provider="google",
            usage=LLMUsage(prompt_tokens=50, completion_tokens=12, total_tokens=62),
            latency_ms=2.0,
            parsed=conv_output,
        ),
        stream_tokens=[
            "Hello! How can I help you today?",
            '\n<citations_json>{"cited_chunk_ids": []}</citations_json>',
        ],
    )
    rag_conv = RAGChatService(
        retrieval_service=_DirectScoreRetrievalService({"initech": [unrelated_chunk]}),
        llm_service=conv_llm,
        memory_manager=memory,
    )

    conv_ans = await rag_conv.answer(tenant_id="initech", session_id="conv-ans", query="Hello!")
    assert conv_ans.citations == []

    # (c) Explicit cited_chunk_ids=["acme-c1"] OR positive-score (0.92) chunk grounding the answer preserves citation.
    grounded_chunk = RetrievalResult(
        chunk_id="acme-c1",
        doc_id="acme-refund-v2",
        tenant_id="acme",
        section="Eligibility",
        version="2.0",
        effective_date="2026-06-01",
        status="active",
        content="Active refund window is 14 calendar days and <= 100 compute hours.",
        score=0.92,
    )
    explicit_output = GroundedAnswerOutput(
        answer="Acme refunds apply within 14 calendar days.",
        sufficient_context=True,
        cited_chunk_ids=["acme-c1"],
    )
    rag_explicit = RAGChatService(
        retrieval_service=_DirectScoreRetrievalService({"acme": [grounded_chunk]}),
        llm_service=_StubLLMService(
            LLMResponse(
                content=explicit_output.model_dump_json(),
                model="gemini-3.5-flash-lite",
                provider="google",
                usage=LLMUsage(prompt_tokens=60, completion_tokens=15, total_tokens=75),
                latency_ms=2.0,
                parsed=explicit_output,
            )
        ),
        memory_manager=memory,
    )
    explicit_ans = await rag_explicit.answer(
        tenant_id="acme", session_id="exp-ans", query="Refund window?"
    )
    assert [c.chunk_id for c in explicit_ans.citations] == ["acme-c1"]

    fallback_grounded_output = GroundedAnswerOutput(
        answer="Acme's active refund window is 14 calendar days and <= 100 compute hours.",
        sufficient_context=True,
        cited_chunk_ids=[],
    )
    rag_grounded_fb = RAGChatService(
        retrieval_service=_DirectScoreRetrievalService({"acme": [grounded_chunk]}),
        llm_service=_StubLLMService(
            LLMResponse(
                content=fallback_grounded_output.model_dump_json(),
                model="gemini-3.5-flash-lite",
                provider="google",
                usage=LLMUsage(prompt_tokens=60, completion_tokens=15, total_tokens=75),
                latency_ms=2.0,
                parsed=fallback_grounded_output,
            )
        ),
        memory_manager=memory,
    )
    grounded_fb_ans = await rag_grounded_fb.answer(
        tenant_id="acme", session_id="fb-grounded-ans", query="What is the refund window?"
    )
    assert [c.chunk_id for c in grounded_fb_ans.citations] == ["acme-c1"]
