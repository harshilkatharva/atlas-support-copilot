"""Pydantic schemas for human-in-the-loop approval checkpoints and decisions."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator


class ApprovalRecord(BaseModel):
    """Persisted approval checkpoint for a state-changing MCP tool invocation."""

    model_config = ConfigDict(extra="forbid")

    approval_id: str
    tenant_id: str
    session_id: str
    request_id: str
    tool_name: Literal["draft_refund"] = "draft_refund"
    tool_args: dict[str, Any]
    idempotency_key: str
    status: Literal["pending", "executing", "execution_failed", "approved", "rejected"] = "pending"
    reviewer_id: str | None = None
    decision_comment: str | None = None
    draft_id: str | None = None
    agent_state: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    decided_at: datetime | None = None


class ApprovalDecisionRequest(BaseModel):
    """Reviewer approval or rejection payload posted to `POST /approvals/{id}/decision`."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    tenant_id: str | None = None
    decision: Literal["approve", "reject"]
    reviewer_id: str = Field(min_length=1, max_length=128)
    description: str = Field(
        min_length=1,
        max_length=2000,
        validation_alias=AliasChoices("description", "comment"),
    )

    @field_validator("reviewer_id", "description")
    @classmethod
    def _reject_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Field cannot be empty or whitespace.")
        return stripped

    @field_validator("tenant_id")
    @classmethod
    def _strip_optional_tenant(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class ApprovalDecisionResponse(BaseModel):
    """Result of executing or rejecting a pending human approval checkpoint."""

    approval_id: str
    tenant_id: str
    session_id: str
    status: Literal["completed", "rejected"]
    decision: Literal["approved", "rejected"]
    reviewer_id: str
    description: str
    draft_id: str | None = None
    tool_output: dict[str, Any] | None = None
    decided_at: datetime


__all__ = [
    "ApprovalDecisionRequest",
    "ApprovalDecisionResponse",
    "ApprovalRecord",
]
