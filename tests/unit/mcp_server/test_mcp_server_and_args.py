"""Blind specification tests for mcp_server (A1 MCP discovery/calls, C4 isolation, A7 arg validation)."""

from __future__ import annotations

import math
import uuid
from typing import Any

import httpx
import pytest
from mcp_server.client import MCPToolCallResult, MCPToolClient, MCPToolSpec
from mcp_server.schemas import (
    READ_ONLY_TOOLS,
    STATE_CHANGING_TOOLS,
    TOOL_ARG_SCHEMAS,
    DraftRefundArgs,
    GetOrderStatusArgs,
    GetTicketArgs,
    validate_tool_arguments,
)
from mcp_server.server import MockAPIClient, create_mcp_server
from pydantic import ValidationError

from core.config import get_settings
from gateway.exceptions import (
    AgentCapExceededError,
    AgentError,
    AtlasError,
    ToolError,
    ToolExecutionError,
    ToolValidationError,
)
from mock_api.main import app as mock_api_app


class _CountingASGITransport(httpx.AsyncBaseTransport):
    """Wraps httpx.ASGITransport to record every HTTP request dispatched to mock_api."""

    def __init__(self, inner: httpx.ASGITransport) -> None:
        self._inner = inner
        self.requests: list[tuple[str, str]] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((request.method, request.url.path))
        return await self._inner.handle_async_request(request)


def test_settings_agent_and_mcp_defaults() -> None:
    """Settings exposes M5 agent loop caps and MCP timeout defaults."""
    settings = get_settings()
    assert settings.max_agent_steps == 6
    assert settings.max_tokens_per_request == 12000
    assert settings.max_wall_clock_seconds == 30.0
    assert settings.max_reflection_revisions == 2
    assert settings.mcp_timeout_seconds == 10.0


def test_m5_exception_hierarchy() -> None:
    """Tool and Agent exceptions inherit cleanly from AtlasError."""
    assert issubclass(ToolError, AtlasError)
    assert issubclass(ToolValidationError, ToolError)
    assert issubclass(ToolExecutionError, ToolError)
    assert issubclass(AgentError, AtlasError)
    assert issubclass(AgentCapExceededError, AgentError)

    val_err = ToolValidationError("Malformed tool argument")
    assert val_err.retryable is False


def test_mcp_tool_classification_and_pydantic_arg_schemas() -> None:
    """READ_ONLY_TOOLS, STATE_CHANGING_TOOLS, and Pydantic arg schemas enforce strict validation."""
    assert frozenset({"get_ticket", "get_order_status"}) == READ_ONLY_TOOLS
    assert frozenset({"draft_refund"}) == STATE_CHANGING_TOOLS
    assert set(TOOL_ARG_SCHEMAS) == {"get_ticket", "get_order_status", "draft_refund"}

    ticket_args = GetTicketArgs(tenant_id="  acme  ", ticket_id="  TKT-1001  ")
    assert ticket_args.tenant_id == "acme"
    assert ticket_args.ticket_id == "TKT-1001"

    order_args = GetOrderStatusArgs(tenant_id=" acme ", order_id=" ORD-1042 ")
    assert order_args.tenant_id == "acme"
    assert order_args.order_id == "ORD-1042"

    refund_args = DraftRefundArgs(
        tenant_id=" acme ",
        order_id=" ORD-1042 ",
        amount_usd=299.0,
        reason="  Accidental Pro Monthly upgrade  ",
        idempotency_key="idem-1",
    )
    assert refund_args.tenant_id == "acme"
    assert refund_args.order_id == "ORD-1042"
    assert refund_args.reason == "Accidental Pro Monthly upgrade"

    with pytest.raises(ValidationError):
        GetTicketArgs.model_validate(
            {"tenant_id": "acme", "ticket_id": "TKT-1001", "unexpected": "extra"}
        )

    with pytest.raises(ValidationError):
        GetOrderStatusArgs.model_validate(
            {"tenant_id": "acme", "order_id": "ORD-1042", "unexpected": 1}
        )

    with pytest.raises(ValidationError):
        DraftRefundArgs.model_validate(
            {
                "tenant_id": "acme",
                "order_id": "ORD-1042",
                "amount_usd": 10.0,
                "reason": "Valid reason",
                "extra_flag": True,
            }
        )


@pytest.mark.parametrize(
    ("tool_name", "bad_args", "expected_tenant"),
    [
        ("unknown_tool", {"tenant_id": "acme"}, None),
        ("get_ticket", {"tenant_id": "acme"}, None),
        ("get_ticket", {"tenant_id": "acme", "ticket_id": "   "}, None),
        ("get_ticket", {"tenant_id": "acme", "ticket_id": "../etc/passwd"}, None),
        ("get_ticket", {"tenant_id": "acme", "ticket_id": "TKT/1001"}, None),
        ("get_ticket", {"tenant_id": "acme", "ticket_id": "TKT-1001", "extra": "x"}, None),
        ("get_order_status", {"tenant_id": "ACME", "order_id": "ORD-1042"}, None),
        ("get_order_status", {"tenant_id": "acme", "order_id": "../ORD-1042"}, None),
        (
            "get_order_status",
            {"tenant_id": "acme", "order_id": "ORD-1042"},
            "globex",
        ),
        (
            "draft_refund",
            {
                "tenant_id": "acme",
                "order_id": "ORD-1042",
                "amount_usd": 0.0,
                "reason": "Zero refund",
            },
            None,
        ),
        (
            "draft_refund",
            {
                "tenant_id": "acme",
                "order_id": "ORD-1042",
                "amount_usd": -25.0,
                "reason": "Negative refund",
            },
            None,
        ),
        (
            "draft_refund",
            {
                "tenant_id": "acme",
                "order_id": "ORD-1042",
                "amount_usd": math.nan,
                "reason": "NaN amount",
            },
            None,
        ),
        (
            "draft_refund",
            {
                "tenant_id": "acme",
                "order_id": "ORD-1042",
                "amount_usd": math.inf,
                "reason": "Inf amount",
            },
            None,
        ),
        (
            "draft_refund",
            {
                "tenant_id": "acme",
                "order_id": "ORD-1042",
                "amount_usd": 50.0,
                "reason": "ab",
            },
            None,
        ),
        (
            "draft_refund",
            {
                "tenant_id": "acme",
                "order_id": "ORD-1042",
                "amount_usd": 50.0,
                "reason": "   ",
            },
            None,
        ),
    ],
)
def test_validate_tool_arguments_rejects_malformed_and_mismatched_tenant(
    tool_name: str,
    bad_args: dict[str, Any],
    expected_tenant: str | None,
) -> None:
    """validate_tool_arguments raises ToolValidationError for malformed, unknown, or cross-tenant args."""
    with pytest.raises(ToolValidationError):
        validate_tool_arguments(tool_name, bad_args, expected_tenant_id=expected_tenant)


async def test_mcp_server_discovery_lists_three_tools_with_schemas() -> None:
    """MCPToolClient.list_tools discovers get_ticket, get_order_status, and draft_refund with JSON schemas."""
    transport = httpx.ASGITransport(app=mock_api_app)
    server = create_mcp_server(transport=transport)
    client = MCPToolClient(server)

    tools = await client.list_tools()
    assert len(tools) == 3
    assert all(isinstance(tool, MCPToolSpec) for tool in tools)
    by_name = {tool.name: tool for tool in tools}
    assert set(by_name) == {"get_ticket", "get_order_status", "draft_refund"}
    for spec in tools:
        assert spec.description.strip()
        assert isinstance(spec.input_schema, dict)
        assert "properties" in spec.input_schema
        assert "tenant_id" in spec.input_schema["properties"]


async def test_mcp_client_calls_mock_api_enforces_isolation_and_blocks_bad_args_before_http() -> (
    None
):
    """MCPToolClient executes valid calls against mock_api, enforces C4, and rejects bad args before HTTP."""
    counting_transport = _CountingASGITransport(httpx.ASGITransport(app=mock_api_app))
    api_client = MockAPIClient(transport=counting_transport)
    server = create_mcp_server(api_client=api_client)
    mcp_client = MCPToolClient(server)

    # Valid get_ticket lookup.
    ticket_res = await mcp_client.call_tool(
        "get_ticket",
        {"tenant_id": "acme", "ticket_id": "TKT-1001"},
        expected_tenant_id="acme",
    )
    assert isinstance(ticket_res, MCPToolCallResult)
    assert ticket_res.ok is True
    assert ticket_res.tool_name == "get_ticket"
    assert ticket_res.data["ticket_id"] == "TKT-1001"
    assert ticket_res.data["tenant_id"] == "acme"
    assert ticket_res.data["order_id"] == "ORD-1042"

    # Valid get_order_status lookup.
    order_res = await mcp_client.call_tool(
        "get_order_status",
        {"tenant_id": "acme", "order_id": "ORD-1042"},
        expected_tenant_id="acme",
    )
    assert order_res.ok is True
    assert order_res.data["order_id"] == "ORD-1042"
    assert order_res.data["amount_usd"] == 299.0
    assert order_res.data["status"] == "paid"

    # Valid draft_refund with idempotency key.
    idem_key = f"mcp-idem-{uuid.uuid4().hex[:8]}"
    draft_one = await mcp_client.call_tool(
        "draft_refund",
        {
            "tenant_id": "acme",
            "order_id": "ORD-1042",
            "amount_usd": 299.0,
            "reason": "Accidental upgrade within 14-day window",
            "idempotency_key": idem_key,
        },
        expected_tenant_id="acme",
    )
    assert draft_one.ok is True
    assert draft_one.data["order_id"] == "ORD-1042"
    assert draft_one.data["tenant_id"] == "acme"
    assert draft_one.data["draft_id"]

    draft_two = await mcp_client.call_tool(
        "draft_refund",
        {
            "tenant_id": "acme",
            "order_id": "ORD-1042",
            "amount_usd": 299.0,
            "reason": "Accidental upgrade within 14-day window",
            "idempotency_key": idem_key,
        },
        expected_tenant_id="acme",
    )
    assert draft_two.ok is True
    assert draft_two.data["draft_id"] == draft_one.data["draft_id"]

    # Cross-tenant lookup against mock_api (globex asking for acme's ORD-1042) fails with ToolExecutionError (403).
    with pytest.raises(ToolExecutionError) as exec_exc:
        await mcp_client.call_tool(
            "get_order_status",
            {"tenant_id": "globex", "order_id": "ORD-1042"},
            expected_tenant_id="globex",
        )
    assert exec_exc.value.tool_name == "get_order_status"
    assert exec_exc.value.status_code == 403

    # Pre-MCP validation failures MUST NOT dispatch any HTTP request to mock_api.
    requests_before = len(counting_transport.requests)

    with pytest.raises(ToolValidationError):
        await mcp_client.call_tool(
            "get_order_status",
            {"tenant_id": "acme", "order_id": "ORD-1042"},
            expected_tenant_id="globex",
        )

    with pytest.raises(ToolValidationError):
        await mcp_client.call_tool(
            "draft_refund",
            {
                "tenant_id": "acme",
                "order_id": "ORD-1042",
                "amount_usd": -10.0,
                "reason": "Bad negative refund",
            },
            expected_tenant_id="acme",
        )

    with pytest.raises(ToolValidationError):
        await mcp_client.call_tool(
            "get_ticket",
            {"tenant_id": "acme", "ticket_id": "../etc/passwd"},
            expected_tenant_id="acme",
        )

    assert len(counting_transport.requests) == requests_before
