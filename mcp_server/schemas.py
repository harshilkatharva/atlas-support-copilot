"""Strict Pydantic v2 tool argument schemas and pre-execution validators (A7, C4)."""

from __future__ import annotations

import math
import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from gateway.exceptions import ToolValidationError

READ_ONLY_TOOLS: frozenset[str] = frozenset({"get_ticket", "get_order_status"})
STATE_CHANGING_TOOLS: frozenset[str] = frozenset({"draft_refund"})

_TENANT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_RESOURCE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")


def _validate_tenant_slug(value: str) -> str:
    if not _TENANT_ID_RE.match(value):
        raise ValueError("tenant_id must be a lowercase alphanumeric slug.")
    return value


def _validate_resource_id(value: str, field_name: str) -> str:
    if not _RESOURCE_ID_RE.match(value):
        raise ValueError(f"{field_name} contains invalid characters or path tokens.")
    return value


class GetTicketArgs(BaseModel):
    """Validated arguments for the read-only `get_ticket` MCP tool."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    tenant_id: str = Field(min_length=1, max_length=64)
    ticket_id: str = Field(min_length=1, max_length=64)

    @field_validator("tenant_id")
    @classmethod
    def _check_tenant(cls, value: str) -> str:
        return _validate_tenant_slug(value)

    @field_validator("ticket_id")
    @classmethod
    def _check_ticket_id(cls, value: str) -> str:
        return _validate_resource_id(value, "ticket_id")


class GetOrderStatusArgs(BaseModel):
    """Validated arguments for the read-only `get_order_status` MCP tool."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    tenant_id: str = Field(min_length=1, max_length=64)
    order_id: str = Field(min_length=1, max_length=64)

    @field_validator("tenant_id")
    @classmethod
    def _check_tenant(cls, value: str) -> str:
        return _validate_tenant_slug(value)

    @field_validator("order_id")
    @classmethod
    def _check_order_id(cls, value: str) -> str:
        return _validate_resource_id(value, "order_id")


class DraftRefundArgs(BaseModel):
    """Validated arguments for the state-changing `draft_refund` MCP tool."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    tenant_id: str = Field(min_length=1, max_length=64)
    order_id: str = Field(min_length=1, max_length=64)
    amount_usd: float = Field(gt=0.0, allow_inf_nan=False)
    reason: str = Field(min_length=3, max_length=1000)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)

    @field_validator("tenant_id")
    @classmethod
    def _check_tenant(cls, value: str) -> str:
        return _validate_tenant_slug(value)

    @field_validator("order_id")
    @classmethod
    def _check_order_id(cls, value: str) -> str:
        return _validate_resource_id(value, "order_id")

    @field_validator("amount_usd", mode="before")
    @classmethod
    def _reject_boolean_amount(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("amount_usd cannot be a boolean.")
        if isinstance(value, (int, float)) and not math.isfinite(float(value)):
            raise ValueError("amount_usd must be a finite positive number.")
        return value


TOOL_ARG_SCHEMAS: dict[str, type[BaseModel]] = {
    "get_ticket": GetTicketArgs,
    "get_order_status": GetOrderStatusArgs,
    "draft_refund": DraftRefundArgs,
}


def validate_tool_arguments(
    tool_name: str,
    arguments: dict[str, Any],
    *,
    expected_tenant_id: str | None = None,
) -> BaseModel:
    """Validate MCP tool name, Pydantic v2 schema, and optional expected tenant ownership."""
    schema = TOOL_ARG_SCHEMAS.get(tool_name)
    if schema is None:
        raise ToolValidationError(f"Unknown MCP tool '{tool_name}'.")

    if not isinstance(arguments, dict):
        raise ToolValidationError(f"Arguments for tool '{tool_name}' must be a mapping.")

    try:
        validated = schema.model_validate(arguments)
    except ValidationError as err:
        raise ToolValidationError(f"Invalid arguments for tool '{tool_name}': {err}") from err

    if expected_tenant_id is not None:
        norm_expected = expected_tenant_id.strip()
        actual_tenant = str(getattr(validated, "tenant_id", ""))
        if actual_tenant != norm_expected:
            raise ToolValidationError(
                f"Tenant mismatch for tool '{tool_name}': expected '{norm_expected}', "
                f"got '{actual_tenant}'."
            )

    return validated


__all__ = [
    "READ_ONLY_TOOLS",
    "STATE_CHANGING_TOOLS",
    "TOOL_ARG_SCHEMAS",
    "DraftRefundArgs",
    "GetOrderStatusArgs",
    "GetTicketArgs",
    "validate_tool_arguments",
]
