"""Pydantic v2 schemas for the Atlas mock backend service."""

from __future__ import annotations

from typing import Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator


class HealthResponse(BaseModel):
    """Health check response."""

    status: Literal["ok"] = "ok"


class TicketRecord(BaseModel):
    """Support ticket record backed by tickets.json."""

    ticket_id: str
    tenant_id: str
    customer_email: str
    subject: str
    description: str
    status: Literal["open", "escalated", "resolved"]
    priority: Literal["P1", "P2", "P3"]
    created_at: str
    order_id: str | None = None


class OrderRecord(BaseModel):
    """Customer order record backed by orders.json."""

    order_id: str
    tenant_id: str
    customer_email: str
    plan: str
    amount_usd: float
    currency: str
    status: Literal["paid", "refunded", "disputed", "pending"]
    purchased_at: str
    usage_hours: float


class RefundDraftRequest(BaseModel):
    """Request payload for drafting a refund."""

    order_id: str = Field(min_length=1)
    amount_usd: float
    reason: str = Field(min_length=1)
    idempotency_key: str = Field(min_length=1)
    tenant_id: str | None = None

    @field_validator("order_id", "reason", "idempotency_key")
    @classmethod
    def _strip_non_empty(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Field must not be blank.")
        return stripped


class RefundDraftResponse(BaseModel):
    """Response payload for a created or idempotently replayed refund draft."""

    draft_id: str
    order_id: str
    tenant_id: str
    amount_usd: float
    reason: str
    idempotency_key: str
    status: Literal["drafted"] = "drafted"


class FaultConfig(BaseModel):
    """Configurable fault-injection state for resilience testing."""

    model_config = ConfigDict(populate_by_name=True)

    status_code: int | None = Field(
        default=None,
        ge=400,
        le=599,
        validation_alias=AliasChoices("status_code", "status"),
    )
    delay_ms: int = Field(
        default=0,
        ge=0,
        le=60000,
        validation_alias=AliasChoices("delay_ms", "latency_ms"),
    )
    target_path: str | None = None


class FaultStatusResponse(BaseModel):
    """Response summarizing active fault-injection configuration."""

    status: Literal["configured", "cleared"]
    fault: FaultConfig
