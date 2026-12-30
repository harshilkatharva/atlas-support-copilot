"""Shared test doubles and helpers for agent unit tests."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Sequence
from typing import Any

import httpx
from pydantic import BaseModel

from gateway.llm.models import ChatMessage, LLMResponse, LLMUsage
from mcp_server.client import MCPToolClient
from mcp_server.server import MockAPIClient, create_mcp_server
from mock_api.main import app as mock_api_app
from retrieval.models import DocumentChunk, RetrievalResult
from retrieval.protocol import VectorStoreAdapter
from retrieval.service import RetrievalService


class DummyLLMProvider:
    """Minimal LLMProvider double for LLMProviderManager subclasses in unit tests."""

    @property
    def provider_name(self) -> str:
        return "fake"

    @property
    def default_model(self) -> str:
        return "gemini-3.5-flash-lite"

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
            model="gemini-3.5-flash-lite",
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


class NoopEmbeddingService:
    """Deterministic unit-vector embedding stub."""

    dimensions: int = 768

    async def embed_query(self, query: str, *, provider: str | None = None) -> list[float]:
        del query, provider
        return [1.0] + [0.0] * 767


class InMemoryRetrievalStore:
    """In-memory VectorStoreAdapter supporting optional simulated latency."""

    def __init__(
        self,
        chunks: list[RetrievalResult] | None = None,
        *,
        delay_seconds: float = 0.0,
        dimensions: int = 768,
    ) -> None:
        self._chunks = list(chunks or [])
        self._delay_seconds = delay_seconds
        self.dimensions = dimensions
        self.queries: list[str] = []
        self.search_windows: list[tuple[float, float]] = []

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
        start = time.perf_counter()
        try:
            logging.getLogger("atlas.test.agent").info("test_retrieval_executed")
            if self._delay_seconds > 0:
                await asyncio.sleep(self._delay_seconds)
            return [c for c in self._chunks if c.tenant_id == tenant_id][:top_k]
        finally:
            self.search_windows.append((start, time.perf_counter()))

    async def search_keyword(
        self,
        tenant_id: str,
        query: str,
        top_k: int = 5,
        *,
        include_superseded: bool = False,
        doc_type: str | None = None,
    ) -> list[RetrievalResult]:
        del include_superseded, doc_type
        self.queries.append(query)
        return [c for c in self._chunks if c.tenant_id == tenant_id][:top_k]


class CountingASGITransport(httpx.AsyncBaseTransport):
    """Wraps httpx.ASGITransport to record HTTP calls to mock_api and optionally delay."""

    def __init__(self, inner: httpx.ASGITransport, *, ticket_delay_seconds: float = 0.0) -> None:
        self._inner = inner
        self._ticket_delay_seconds = ticket_delay_seconds
        self.requests: list[tuple[str, str]] = []
        self.ticket_windows: list[tuple[float, float]] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((request.method, request.url.path))
        if request.url.path.startswith("/tickets/"):
            start = time.perf_counter()
            try:
                if self._ticket_delay_seconds > 0:
                    await asyncio.sleep(self._ticket_delay_seconds)
                return await self._inner.handle_async_request(request)
            finally:
                self.ticket_windows.append((start, time.perf_counter()))
        return await self._inner.handle_async_request(request)


def make_sample_chunk(
    *,
    chunk_id: str = "acme-c1",
    doc_id: str = "acme-refund-v2",
    tenant_id: str = "acme",
    section: str = "Eligibility",
    content: str = "14 calendar days and <= 100 compute hours.",
    score: float = 0.95,
) -> RetrievalResult:
    return RetrievalResult(
        chunk_id=chunk_id,
        doc_id=doc_id,
        tenant_id=tenant_id,
        section=section,
        version="2.0",
        effective_date="2026-06-01",
        status="active",
        content=content,
        score=score,
    )


def make_retrieval_service(
    chunks: list[RetrievalResult] | None = None,
    *,
    delay_seconds: float = 0.0,
) -> tuple[RetrievalService, InMemoryRetrievalStore]:
    store = InMemoryRetrievalStore(chunks, delay_seconds=delay_seconds)
    adapter: VectorStoreAdapter = store
    embedder: Any = NoopEmbeddingService()
    svc = RetrievalService(
        store=adapter,
        embedding_service=embedder,
        reranker=None,
        enable_reranking=False,
    )
    return svc, store


def make_mcp_client(
    *, ticket_delay_seconds: float = 0.0
) -> tuple[MCPToolClient, CountingASGITransport]:
    counting = CountingASGITransport(
        httpx.ASGITransport(app=mock_api_app),
        ticket_delay_seconds=ticket_delay_seconds,
    )
    mcp_client = MCPToolClient(create_mcp_server(api_client=MockAPIClient(transport=counting)))
    return mcp_client, counting
