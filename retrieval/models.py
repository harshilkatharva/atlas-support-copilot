"""Pydantic v2 data contracts for tenant-scoped retrieval."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


class DocumentChunk(BaseModel):
    """A single indexed knowledge base chunk belonging to one tenant."""

    chunk_id: str
    doc_id: str
    tenant_id: str
    source_path: str = ""
    section: str = ""
    version: str = ""
    effective_date: str = ""
    status: Literal["active", "superseded"] = "active"
    doc_type: str = ""
    title: str = ""
    content: str
    content_hash: str = ""
    chunk_index: int = 0
    embedding: list[float] | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("tenant_id")
    @classmethod
    def _validate_tenant_id(cls, value: str) -> str:
        clean = value.strip()
        if not clean:
            raise ValueError("tenant_id must be a non-empty string.")
        return clean


class RetrievalQuery(BaseModel):
    """Structured tenant-scoped retrieval request."""

    tenant_id: str
    query: str
    top_k: int = Field(default=5, gt=0)
    search_mode: Literal["dense", "sparse", "hybrid"] = "hybrid"
    rerank: bool = True
    rerank_top_k: int | None = Field(default=None, gt=0)
    include_superseded: bool = False
    doc_type: str | None = None
    sanitize: bool = True

    @field_validator("tenant_id")
    @classmethod
    def _validate_tenant_id(cls, value: str) -> str:
        clean = value.strip()
        if not clean:
            raise ValueError("tenant_id is required and cannot be empty.")
        return clean

    @field_validator("query")
    @classmethod
    def _validate_query(cls, value: str) -> str:
        clean = value.strip()
        if not clean:
            raise ValueError("query is required and cannot be empty.")
        return clean


class RetrievalResult(BaseModel):
    """Single retrieved and optionally reranked/sanitized chunk result."""

    chunk_id: str
    doc_id: str
    tenant_id: str
    source_path: str = ""
    section: str = ""
    version: str = ""
    effective_date: str = ""
    status: Literal["active", "superseded"] = "active"
    content: str
    score: float
    rank: int = 1
    metadata: dict[str, Any] = Field(default_factory=dict)
    injection_detected: bool = False


class RetrievalResponse(BaseModel):
    """Structured response returned by RetrievalService.search."""

    tenant_id: str
    query: str
    results: list[RetrievalResult] = Field(default_factory=list)
    total_results: int = 0
    search_mode: Literal["dense", "sparse", "hybrid"] = "hybrid"
    reranked: bool = False
    degraded_to_sparse: bool = False
    latency_ms: float = 0.0
    embedding_cost_usd: float = 0.0
    embedding_prompt_tokens: int = 0


__all__ = [
    "DocumentChunk",
    "RetrievalQuery",
    "RetrievalResponse",
    "RetrievalResult",
]
