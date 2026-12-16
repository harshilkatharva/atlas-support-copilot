"""MCP client wrapper providing tool discovery, pre-execution validation, and structured calls."""

from __future__ import annotations

import json
import logging
import time
from typing import Any

import mcp
from mcp.client.stdio import StdioServerParameters
from mcp.server.mcpserver import MCPServer
from pydantic import BaseModel, Field

from gateway.exceptions import ToolExecutionError, ToolValidationError
from gateway.observability import ObservabilityEvent, get_logger, safe_log
from mcp_server.schemas import DraftRefundArgs, validate_tool_arguments
from mcp_server.server import create_mcp_server

_logger = get_logger("atlas.mcp.client")


class MCPToolSpec(BaseModel):
    """Discovered MCP tool metadata exposed to the agent planner."""

    name: str
    description: str = ""
    input_schema: dict[str, Any] = Field(default_factory=dict)


class MCPToolCallResult(BaseModel):
    """Structured result from an MCP tool invocation."""

    tool_name: str
    ok: bool = True
    data: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    status_code: int | None = None
    latency_ms: float = 0.0


def _extract_result_payload(result: mcp.types.CallToolResult) -> dict[str, Any]:
    if isinstance(result.structured_content, dict):
        return dict(result.structured_content)

    text_parts: list[str] = []
    for item in result.content:
        text = getattr(item, "text", None)
        if isinstance(text, str) and text.strip():
            text_parts.append(text.strip())

    combined = "\n".join(text_parts).strip()
    if combined.startswith("{"):
        try:
            loaded = json.loads(combined)
            if isinstance(loaded, dict):
                return loaded
        except ValueError:
            pass
    return {"raw": combined} if combined else {}


def _parse_mcp_error_payload(result: mcp.types.CallToolResult) -> tuple[str, int | None, bool]:
    text_parts = [
        str(getattr(item, "text", "")).strip()
        for item in result.content
        if getattr(item, "text", None)
    ]
    raw_msg = " ".join(text_parts).strip() or "MCP tool execution failed."

    json_start = raw_msg.find("{")
    if json_start != -1:
        candidate = raw_msg[json_start:]
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict) and "detail" in parsed:
                status_raw = parsed.get("status_code")
                status_code = int(status_raw) if isinstance(status_raw, int) else None
                retryable = bool(parsed.get("retryable", False))
                return str(parsed["detail"]), status_code, retryable
        except ValueError:
            pass

    return raw_msg, None, False


class MCPToolClient:
    """Client adapter connecting to `MCPServer` (in-memory, stdio, or HTTP) via the official MCP SDK."""

    def __init__(
        self,
        server_or_target: MCPServer | StdioServerParameters | str | None = None,
    ) -> None:
        self._target: MCPServer | StdioServerParameters | str = (
            server_or_target if server_or_target is not None else create_mcp_server()
        )

    async def list_tools(self) -> list[MCPToolSpec]:
        """Discover registered MCP tools and their JSON schemas."""
        async with mcp.Client(self._target) as client:
            response = await client.list_tools()

        specs = [
            MCPToolSpec(
                name=tool.name,
                description=tool.description or "",
                input_schema=dict(
                    getattr(tool, "input_schema", None) or getattr(tool, "inputSchema", None) or {}
                ),
            )
            for tool in response.tools
        ]
        safe_log(
            _logger,
            logging.INFO,
            "Discovered MCP tools",
            event=ObservabilityEvent.MCP_DISCOVERY,
            tool_count=len(specs),
            tools=[spec.name for spec in specs],
        )
        return specs

    async def call_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        expected_tenant_id: str | None = None,
    ) -> MCPToolCallResult:
        """Validate arguments strictly with Pydantic v2, then execute the tool over MCP."""
        validated = validate_tool_arguments(
            tool_name,
            arguments,
            expected_tenant_id=expected_tenant_id,
        )
        clean_args = validated.model_dump()
        if isinstance(validated, DraftRefundArgs) and not validated.idempotency_key:
            raise ToolValidationError("draft_refund requires a non-empty idempotency_key.")

        tenant_id = str(clean_args.get("tenant_id", ""))
        safe_log(
            _logger,
            logging.INFO,
            "Calling MCP tool",
            event=ObservabilityEvent.MCP_TOOL_CALL_START,
            tool_name=tool_name,
            tenant_id=tenant_id,
        )

        start = time.perf_counter()
        try:
            async with mcp.Client(self._target) as client:
                raw_result = await client.call_tool(tool_name, clean_args)
        except Exception as err:
            latency_ms = round((time.perf_counter() - start) * 1000, 2)
            safe_log(
                _logger,
                logging.ERROR,
                f"MCP transport error calling {tool_name}: {err}",
                event=ObservabilityEvent.MCP_TOOL_CALL_FAILED,
                tool_name=tool_name,
                tenant_id=tenant_id,
                latency_ms=latency_ms,
            )
            raise ToolExecutionError(
                f"MCP transport error calling '{tool_name}': {err}",
                tool_name=tool_name,
                retryable=True,
            ) from err

        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        if raw_result.is_error:
            detail, status_code, retryable = _parse_mcp_error_payload(raw_result)
            error_event = (
                ObservabilityEvent.MCP_TOOL_TIMEOUT
                if status_code == 504
                else ObservabilityEvent.MCP_TOOL_CALL_FAILED
            )
            safe_log(
                _logger,
                logging.WARNING,
                f"MCP tool '{tool_name}' failed: {detail}",
                event=error_event,
                tool_name=tool_name,
                tenant_id=tenant_id,
                status_code=status_code,
                latency_ms=latency_ms,
            )
            raise ToolExecutionError(
                detail,
                tool_name=tool_name,
                status_code=status_code,
                retryable=retryable,
            )

        payload = _extract_result_payload(raw_result)
        status_code = 201 if tool_name == "draft_refund" else 200
        safe_log(
            _logger,
            logging.INFO,
            "MCP tool call succeeded",
            event=ObservabilityEvent.MCP_TOOL_CALL_SUCCESS,
            tool_name=tool_name,
            tenant_id=tenant_id,
            status_code=status_code,
            latency_ms=latency_ms,
        )
        return MCPToolCallResult(
            tool_name=tool_name,
            ok=True,
            data=payload,
            status_code=status_code,
            latency_ms=latency_ms,
        )


__all__ = [
    "MCPToolCallResult",
    "MCPToolClient",
    "MCPToolSpec",
]
