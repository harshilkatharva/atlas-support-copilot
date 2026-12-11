"""Protocols for vector store adapters and pluggable rerankers."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from .models import DocumentChunk, RetrievalResult


@runtime_checkable
class VectorStoreAdapter(Protocol):
    """Protocol defining tenant-isolated vector + keyword storage and search."""

    @property
    def dimensions(self) -> int:
        """Expected embedding vector dimensionality."""
        ...

    async def initialize_schema(self) -> None:
        """Create required database extensions, tables, indexes, and RLS policies."""
        ...

    async def get_document_hash(self, tenant_id: str, doc_id: str) -> str | None:
        """Return stored content_hash for (tenant_id, doc_id) or None if missing."""
        ...

    async def upsert_document_and_chunks(
        self,
        doc_meta: dict[str, Any],
        chunks: list[DocumentChunk],
    ) -> int:
        """Atomically upsert document metadata and replace its chunks for the tenant."""
        ...

    async def search_vector(
        self,
        tenant_id: str,
        query_vector: list[float],
        top_k: int = 5,
        *,
        include_superseded: bool = False,
        doc_type: str | None = None,
    ) -> list[RetrievalResult]:
        """Execute tenant-filtered dense vector similarity search."""
        ...

    async def search_keyword(
        self,
        tenant_id: str,
        query: str,
        top_k: int = 5,
        *,
        include_superseded: bool = False,
        doc_type: str | None = None,
    ) -> list[RetrievalResult]:
        """Execute tenant-filtered full-text keyword search."""
        ...


@runtime_checkable
class RerankerProtocol(Protocol):
    """Protocol for pluggable retrieval candidate rerankers."""

    async def rerank(
        self,
        query: str,
        results: list[RetrievalResult],
        top_k: int,
    ) -> list[RetrievalResult]:
        """Re-score candidate results against the query and return the top_k items."""
        ...


__all__ = [
    "RerankerProtocol",
    "VectorStoreAdapter",
]
