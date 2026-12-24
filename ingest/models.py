"""Pydantic v2 models for document parsing and knowledge base ingestion."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class ParsedDocument(BaseModel):
    """Normalized representation of a parsed Markdown or PDF knowledge base document."""

    doc_id: str
    tenant_id: str
    title: str = ""
    doc_type: str = ""
    source_path: str
    version: str = "1.0"
    effective_date: str = ""
    status: Literal["active", "superseded"] = "active"
    supersedes: str | None = None
    content: str
    content_hash: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class IngestResult(BaseModel):
    """Summary counters and diagnostics produced by an ingestion run."""

    documents_processed: int = 0
    chunks_created: int = 0
    skipped: int = 0
    tokens_used: int = 0
    cost_usd: float = 0.0
    warnings: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


__all__ = [
    "IngestResult",
    "ParsedDocument",
]
