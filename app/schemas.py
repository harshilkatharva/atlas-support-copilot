"""Pydantic v2 HTTP request and response schemas for the Atlas FastAPI service."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from memory.models import MemoryMessage


class Citation(BaseModel):
    """Grounded source citation linked to a retrieved KB chunk."""

    doc_id: str
    section: str = ""
    version: str = ""
    chunk_id: str = ""
    source_path: str = ""
    score: float | None = None


class ChatRequest(BaseModel):
    """Request payload for POST /chat."""

    tenant_id: str | None = None
    session_id: str = "default"
    query: str
    stream: bool = False
    mode: Literal["rag", "agent"] = "rag"
    top_k: int = Field(default=5, gt=0)
    search_mode: Literal["dense", "sparse", "hybrid"] = "hybrid"
    include_superseded: bool = False

    @field_validator("query")
    @classmethod
    def _validate_query(cls, value: str) -> str:
        clean = value.strip()
        if not clean:
            raise ValueError("query must be a non-empty string.")
        return clean

    @field_validator("session_id")
    @classmethod
    def _validate_session_id(cls, value: str) -> str:
        clean = value.strip()
        if not clean:
            raise ValueError("session_id must be a non-empty string.")
        return clean


class ChatResponse(BaseModel):
    """Response payload for non-streaming POST /chat (and SSE 'done' event)."""

    request_id: str
    tenant_id: str
    session_id: str
    answer: str
    citations: list[Citation] = Field(default_factory=list)
    abstained: bool = False
    status: str = "completed"
    cap_exceeded_reason: str | None = None
    plan: Any = None
    pending_action: Any = None
    traces: list[Any] = Field(default_factory=list)
    reflection: Any = None
    step_count: int = 0
    tokens_used: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    model: str = ""
    provider: str = ""
    fallback_used: bool = False
    guardrail_triggered: bool = False
    session_summary: str = ""
    compacted: bool = False
    session_compacted: bool = False
    degraded_to_sparse: bool = False
    user_pinned: bool = False
    pin_reason: str = ""
    latency_ms: float = 0.0


class IngestRequest(BaseModel):
    """Request payload for POST /ingest."""

    tenant_id: str = "all"
    path: str = "kb"
    force_reindex: bool = False


class IngestResponse(BaseModel):
    """Summary counters returned by POST /ingest."""

    documents_processed: int = 0
    chunks_created: int = 0
    skipped: int = 0
    tokens_used: int = 0
    cost_usd: float = 0.0
    warnings: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


class HealthResponse(BaseModel):
    """Liveness response returned by GET /healthz."""

    status: str = "ok"


class ReadyResponse(BaseModel):
    """Readiness response returned by GET /readyz."""

    status: str
    postgres: bool = True
    config: bool = True
    details: dict[str, str] = Field(default_factory=dict)
    checks: dict[str, str] = Field(default_factory=dict)


class SessionHistoryResponse(BaseModel):
    """Session memory state returned by GET /sessions/{session_id}."""

    tenant_id: str
    session_id: str
    summary: str = ""
    messages: list[MemoryMessage] = Field(default_factory=list)
    total_tokens: int = 0
    compacted_count: int = 0

    @model_validator(mode="before")
    @classmethod
    def _accept_compaction_count_alias(cls, data: Any) -> Any:
        if isinstance(data, dict) and "compaction_count" in data and "compacted_count" not in data:
            updated = dict(data)
            updated["compacted_count"] = updated.pop("compaction_count")
            return updated
        return data

    @property
    def compaction_count(self) -> int:
        """Backward-compatible alias for compacted_count."""
        return self.compacted_count


class TenantBudgetResponse(BaseModel):
    """Strict tenant-scoped daily budget status returned by GET /budgets."""

    model_config = ConfigDict(extra="forbid")

    tenant_id: str
    tenant_daily_usd: float
    tenant_daily_limit_usd: float


__all__ = [
    "ChatRequest",
    "ChatResponse",
    "Citation",
    "HealthResponse",
    "IngestRequest",
    "IngestResponse",
    "ReadyResponse",
    "SessionHistoryResponse",
    "TenantBudgetResponse",
]
