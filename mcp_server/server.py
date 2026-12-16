"""Official MCP tool server (`get_ticket`, `get_order_status`, `draft_refund`) backed by mock_api."""

from __future__ import annotations

import json
from typing import Any

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError as MCPProtocolToolError
from pydantic import BaseModel

from core.config import get_settings
from gateway.exceptions import ToolExecutionError, ToolValidationError
from mcp_server.schemas import (
    DraftRefundArgs,
    GetOrderStatusArgs,
    GetTicketArgs,
    validate_tool_arguments,
)

_RETRYABLE_STATUS_CODES = frozenset({408, 429, 500, 502, 503, 504})


def _require_arg_model[ArgsT: BaseModel](validated: BaseModel, expected: type[ArgsT]) -> ArgsT:
    if not isinstance(validated, expected):
        raise ToolValidationError(
            f"Validated tool arguments expected {expected.__name__}, "
            f"got {type(validated).__name__}."
        )
    return validated


def _serialize_mcp_error(
    detail: str,
    *,
    status_code: int | None = None,
    retryable: bool = False,
) -> str:
    return json.dumps(
        {
            "detail": detail,
            "status_code": status_code,
            "retryable": retryable,
        }
    )


class MockAPIClient:
    """Async HTTP client wrapping the standalone Atlas `mock_api` service."""

    def __init__(
        self,
        base_url: str | None = None,
        *,
        timeout_seconds: float | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        settings = get_settings()
        self.base_url = (base_url or settings.mock_api_url).rstrip("/")
        self.timeout_seconds = (
            timeout_seconds if timeout_seconds is not None else settings.mcp_timeout_seconds
        )
        self._transport = transport

    async def _request(
        self,
        method: str,
        path: str,
        *,
        tool_name: str,
        tenant_id: str,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        headers = {"X-Tenant-ID": tenant_id}
        try:
            async with httpx.AsyncClient(
                base_url=self.base_url,
                timeout=self.timeout_seconds,
                transport=self._transport,
            ) as client:
                response = await client.request(
                    method,
                    path,
                    headers=headers,
                    params=params,
                    json=json_body,
                )
        except httpx.TimeoutException as err:
            raise ToolExecutionError(
                f"Tool '{tool_name}' timed out after {self.timeout_seconds}s calling {path}.",
                tool_name=tool_name,
                status_code=504,
                retryable=True,
            ) from err
        except httpx.HTTPError as err:
            raise ToolExecutionError(
                f"Transport error in tool '{tool_name}' calling {path}: {err}",
                tool_name=tool_name,
                status_code=503,
                retryable=True,
            ) from err

        if response.status_code >= 400:
            detail = f"HTTP {response.status_code} calling {path}."
            try:
                payload = response.json()
                if isinstance(payload, dict) and payload.get("detail"):
                    detail = str(payload["detail"])
            except ValueError:
                if response.text.strip():
                    detail = response.text.strip()
            raise ToolExecutionError(
                detail,
                tool_name=tool_name,
                status_code=response.status_code,
                retryable=response.status_code in _RETRYABLE_STATUS_CODES,
            )

        data = response.json()
        return dict(data) if isinstance(data, dict) else {"result": data}

    async def get_ticket(self, *, tenant_id: str, ticket_id: str) -> dict[str, Any]:
        """Fetch a tenant-owned support ticket from `mock_api`."""
        validated = _require_arg_model(
            validate_tool_arguments(
                "get_ticket",
                {"tenant_id": tenant_id, "ticket_id": ticket_id},
            ),
            GetTicketArgs,
        )
        return await self._request(
            "GET",
            f"/tickets/{validated.ticket_id}",
            tool_name="get_ticket",
            tenant_id=validated.tenant_id,
            params={"tenant_id": validated.tenant_id},
        )

    async def get_order_status(self, *, tenant_id: str, order_id: str) -> dict[str, Any]:
        """Fetch a tenant-owned customer order from `mock_api`."""
        validated = _require_arg_model(
            validate_tool_arguments(
                "get_order_status",
                {"tenant_id": tenant_id, "order_id": order_id},
            ),
            GetOrderStatusArgs,
        )
        return await self._request(
            "GET",
            f"/orders/{validated.order_id}",
            tool_name="get_order_status",
            tenant_id=validated.tenant_id,
            params={"tenant_id": validated.tenant_id},
        )

    async def draft_refund(
        self,
        *,
        tenant_id: str,
        order_id: str,
        amount_usd: float,
        reason: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Create or replay an idempotent refund draft on `mock_api`."""
        validated = _require_arg_model(
            validate_tool_arguments(
                "draft_refund",
                {
                    "tenant_id": tenant_id,
                    "order_id": order_id,
                    "amount_usd": amount_usd,
                    "reason": reason,
                    "idempotency_key": idempotency_key,
                },
            ),
            DraftRefundArgs,
        )
        if not validated.idempotency_key:
            raise ToolValidationError("draft_refund requires a non-empty idempotency_key.")
        return await self._request(
            "POST",
            "/refunds/draft",
            tool_name="draft_refund",
            tenant_id=validated.tenant_id,
            json_body={
                "tenant_id": validated.tenant_id,
                "order_id": validated.order_id,
                "amount_usd": validated.amount_usd,
                "reason": validated.reason,
                "idempotency_key": validated.idempotency_key,
            },
        )


def create_mcp_server(
    api_client: MockAPIClient | None = None,
    *,
    base_url: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> MCPServer:
    """Create an official MCPServer exposing tenant-scoped ticket, order, and refund tools."""
    resolved_client = api_client or MockAPIClient(base_url=base_url, transport=transport)
    server = MCPServer(
        name="atlas-support-tools",
        version="0.1.0",
        instructions=(
            "Tenant-isolated support tools for Northwind Cloud (`get_ticket`, "
            "`get_order_status`, `draft_refund`). State-changing `draft_refund` "
            "calls must pass human approval and include an idempotency_key."
        ),
    )

    @server.tool(
        name="get_ticket",
        description="Read-only lookup of a tenant-owned support ticket by ticket_id.",
    )
    async def get_ticket(tenant_id: str, ticket_id: str) -> dict[str, Any]:
        try:
            return await resolved_client.get_ticket(tenant_id=tenant_id, ticket_id=ticket_id)
        except ToolValidationError as err:
            raise MCPProtocolToolError(
                _serialize_mcp_error(err.message, status_code=422, retryable=False)
            ) from err
        except ToolExecutionError as err:
            raise MCPProtocolToolError(
                _serialize_mcp_error(
                    err.message,
                    status_code=err.status_code,
                    retryable=err.retryable,
                )
            ) from err

    @server.tool(
        name="get_order_status",
        description="Read-only lookup of a tenant-owned order status, plan, and usage hours.",
    )
    async def get_order_status(tenant_id: str, order_id: str) -> dict[str, Any]:
        try:
            return await resolved_client.get_order_status(tenant_id=tenant_id, order_id=order_id)
        except ToolValidationError as err:
            raise MCPProtocolToolError(
                _serialize_mcp_error(err.message, status_code=422, retryable=False)
            ) from err
        except ToolExecutionError as err:
            raise MCPProtocolToolError(
                _serialize_mcp_error(
                    err.message,
                    status_code=err.status_code,
                    retryable=err.retryable,
                )
            ) from err

    @server.tool(
        name="draft_refund",
        description=(
            "State-changing creation of an idempotent refund draft. "
            "Requires prior human approval and idempotency_key."
        ),
    )
    async def draft_refund(
        tenant_id: str,
        order_id: str,
        amount_usd: float,
        reason: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        try:
            return await resolved_client.draft_refund(
                tenant_id=tenant_id,
                order_id=order_id,
                amount_usd=amount_usd,
                reason=reason,
                idempotency_key=idempotency_key,
            )
        except ToolValidationError as err:
            raise MCPProtocolToolError(
                _serialize_mcp_error(err.message, status_code=422, retryable=False)
            ) from err
        except ToolExecutionError as err:
            raise MCPProtocolToolError(
                _serialize_mcp_error(
                    err.message,
                    status_code=err.status_code,
                    retryable=err.retryable,
                )
            ) from err

    return server


__all__ = [
    "MockAPIClient",
    "create_mcp_server",
]


if __name__ == "__main__":
    create_mcp_server().run()
