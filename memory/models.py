"""Pydantic v2 models for bounded multi-tenant session conversation memory."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field, model_validator


class MemoryMessage(BaseModel):
    """Single persisted conversation turn inside a tenant-scoped session."""

    id: str = Field(default_factory=lambda: uuid4().hex)
    tenant_id: str = ""
    session_id: str = ""
    role: Literal["system", "user", "assistant", "tool"]
    content: str
    token_count: int = 0
    pinned: bool = False
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _accept_message_id_alias(cls, data: Any) -> Any:
        if isinstance(data, dict) and "message_id" in data and "id" not in data:
            updated = dict(data)
            updated["id"] = updated.pop("message_id")
            return updated
        return data

    @model_validator(mode="after")
    def _reject_pinned_system_message(self) -> MemoryMessage:
        if self.pinned and self.role == "system":
            raise ValueError("System messages cannot be pinned.")
        return self

    @property
    def message_id(self) -> str:
        """Backward-compatible alias for id."""
        return self.id


class SessionState(BaseModel):
    """Active session history, compacted summary, and token counters."""

    tenant_id: str
    session_id: str
    summary: str = ""
    summary_tokens: int = 0
    messages: list[MemoryMessage] = Field(default_factory=list)
    total_tokens: int = 0
    compacted_count: int = 0
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    last_compaction_prompt_tokens: int = 0
    last_compaction_completion_tokens: int = 0
    last_compaction_tokens: int = 0
    last_compaction_cost_usd: float = 0.0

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


__all__ = [
    "MemoryMessage",
    "SessionState",
]
