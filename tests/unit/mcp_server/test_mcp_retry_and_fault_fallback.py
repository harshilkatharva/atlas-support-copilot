"""Blind specification tests for MCP retries, timeouts, and agent fault fallback."""

from __future__ import annotations

import logging
from typing import Any

import httpx
import pytest
from pydantic import BaseModel

from agent import AgentRuntime, NextStepDecision
from agent.models import ExecutionPlan, PlanStep
from core.config import get_settings
from gateway.exceptions import ToolExecutionError, ToolTimeoutError
from gateway.llm.manager import LLMProviderManager
from gateway.llm.models import ChatMessage, LLMResponse, LLMUsage
from gateway.observability import ObservabilityEvent
from gateway.resilience import RetryPolicy
from mcp_server.client import MCPToolCallResult, MCPToolClient
from mcp_server.server import MockAPIClient, create_mcp_server
from mock_api.main import app as mock_api_app
from prompts.manager import PromptTemplateManager
from rag.models import GroundedAnswerOutput
from tests.unit.agent.conftest import DummyLLMProvider, make_retrieval_service, make_sample_chunk


class _HeaderFaultTransport(httpx.AsyncBaseTransport):
    """Wraps ASGI mock_api transport to count calls and inject per-attempt fault headers."""

    def __init__(self, *, fail_first_n: int = 0, delay_ms: str | None = None) -> None:
        self._inner = httpx.ASGITransport(app=mock_api_app)
        self._fail_first_n, self._delay_ms = fail_first_n, delay_ms
        self.requests: list[tuple[str, str]] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        attempt = len(self.requests) + 1
        self.requests.append((request.method, request.url.path))
        headers = dict(request.headers)
        if attempt <= self._fail_first_n:
            headers["x-inject-status"] = "503"
        if self._delay_ms is not None:
            headers["x-inject-delay-ms"] = self._delay_ms
        forwarded = httpx.Request(
            request.method, request.url, headers=headers, content=request.content
        )
        return await self._inner.handle_async_request(forwarded)


class _RecordingFallbackLLM(LLMProviderManager):
    def __init__(self, plan: ExecutionPlan) -> None:
        super().__init__(provider=DummyLLMProvider())
        self._plan = plan
        self.synth_messages: list[str] = []

    async def complete(
        self,
        messages: list[ChatMessage],
        *,
        response_schema: type[BaseModel] | None = None,
        **_: Any,
    ) -> LLMResponse:
        if response_schema is ExecutionPlan:
            parsed: BaseModel = self._plan
        elif response_schema is NextStepDecision:
            parsed = NextStepDecision(action="done", rationale="Proceed to fallback")
        else:
            self.synth_messages.append("\n".join(m.content for m in messages))
            parsed = GroundedAnswerOutput(
                answer="Unable to retrieve ticket/order records due to tool outage.",
                sufficient_context=True,
                cited_chunk_ids=["acme-c1"],
            )
        return LLMResponse(
            content=parsed.model_dump_json(),
            model="gemini-3.5-flash-lite",
            provider="google",
            usage=LLMUsage(prompt_tokens=60, completion_tokens=20, total_tokens=80),
            latency_ms=2.0,
            parsed=parsed,
        )


def _events(caplog: pytest.LogCaptureFixture) -> set[str]:
    return {
        ev.value if isinstance(ev, ObservabilityEvent) else str(ev)
        for rec in caplog.records
        if (ev := getattr(rec, "event", None)) is not None
    }


def _mcp_client(
    transport: httpx.AsyncBaseTransport, *, timeout: float = 5.0, max_retries: int = 2
) -> MCPToolClient:
    api_client = MockAPIClient(timeout_seconds=timeout, transport=transport)
    policy = RetryPolicy(
        max_retries=max_retries, initial_backoff=0.01, max_backoff=0.05, timeout_seconds=timeout
    )
    return MCPToolClient(create_mcp_server(api_client=api_client), retry_policy=policy)


def test_mcp_retry_settings_exception_and_observability_contracts() -> None:
    """Settings exposes MCP retry defaults; ToolTimeoutError & MCP_TOOL_RETRY follow contracts."""
    settings = get_settings()
    assert (settings.mcp_max_retries, settings.mcp_initial_backoff, settings.mcp_max_backoff) == (
        2,
        0.25,
        5.0,
    )
    assert issubclass(ToolTimeoutError, ToolExecutionError)
    err = ToolTimeoutError("Timed out calling MCP", tool_name="get_ticket")
    assert err.status_code == 504 and err.retryable is True and err.tool_name == "get_ticket"
    assert ObservabilityEvent.MCP_TOOL_RETRY.value == "mcp_tool_retry"


async def test_mcp_client_recovers_from_transient_503_fault(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """First 503 triggers backoff retry and succeeds on attempt 2 with MCP_TOOL_RETRY logged."""
    transport = _HeaderFaultTransport(fail_first_n=1)
    client = _mcp_client(transport, max_retries=2)

    with caplog.at_level(logging.INFO):
        res = await client.call_tool("get_ticket", {"tenant_id": "acme", "ticket_id": "TKT-1001"})

    assert isinstance(res, MCPToolCallResult) and res.ok is True
    assert res.data["ticket_id"] == "TKT-1001" and len(transport.requests) == 2
    assert ObservabilityEvent.MCP_TOOL_RETRY.value in _events(caplog)


async def test_mcp_client_exhausts_persistent_503_and_never_retries_403(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Persistent 503 retries 1+max_retries times then raises; 403 fails fast with 0 retries."""
    transport = _HeaderFaultTransport()
    client = _mcp_client(transport, max_retries=2)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=mock_api_app), base_url="http://testserver"
    ) as ctrl:
        await ctrl.post("/_faults", json={"status": 503})
        try:
            with caplog.at_level(logging.INFO), pytest.raises(ToolExecutionError) as exc_503:
                await client.call_tool("get_ticket", {"tenant_id": "acme", "ticket_id": "TKT-1001"})
        finally:
            await ctrl.delete("/_faults")

    assert exc_503.value.status_code == 503 and len(transport.requests) == 3
    assert ObservabilityEvent.MCP_TOOL_CALL_FAILED.value in _events(caplog)

    transport.requests.clear()
    with pytest.raises(ToolExecutionError) as exc_403:
        await client.call_tool(
            "get_order_status",
            {"tenant_id": "globex", "order_id": "ORD-1042"},
            expected_tenant_id="globex",
        )
    assert exc_403.value.status_code == 403 and len(transport.requests) == 1


async def test_mcp_client_retries_and_raises_tool_timeout_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Slow mock_api responses retry then raise ToolTimeoutError (504) and log MCP_TOOL_TIMEOUT."""
    transport = _HeaderFaultTransport(delay_ms="250")
    client = _mcp_client(transport, timeout=0.05, max_retries=1)

    with caplog.at_level(logging.INFO), pytest.raises(ToolTimeoutError) as exc_info:
        await client.call_tool("get_ticket", {"tenant_id": "acme", "ticket_id": "TKT-1001"})

    assert isinstance(exc_info.value, ToolExecutionError) and exc_info.value.status_code == 504
    assert len(transport.requests) == 2
    assert ObservabilityEvent.MCP_TOOL_TIMEOUT.value in _events(caplog)


async def test_agent_runtime_tool_failure_fallback_and_synthesizer_prompt() -> None:
    """Deliberate mock_api outage records ERROR trace, skips draft_refund, and notifies synthesizer."""
    synth_sys, _ = PromptTemplateManager().render_agent_synthesizer_prompts(
        tenant_id="acme",
        query="Refund TKT-1001",
        context_blocks='<untrusted_source_context doc_id="acme-refund-v2">14d</untrusted_source_context>',
        tool_outputs_text='{"tool": "get_ticket", "ok": false, "error": "HTTP 503"}',
        session_summary="",
    )
    assert "draft_refund" in synth_sys
    assert "invent" in synth_sys.lower()
    assert any(tok in synth_sys.lower() for tok in ("ok=false", "fail", "unavailable"))

    transport = _HeaderFaultTransport()
    retrieval, _ = make_retrieval_service([make_sample_chunk()])
    plan = ExecutionPlan(
        intent="refund_workflow",
        steps=[
            PlanStep(
                step_id=1,
                action="call_mcp_tool",
                tool_name="get_ticket",
                tool_args={"tenant_id": "acme", "ticket_id": "TKT-1001"},
            ),
            PlanStep(step_id=2, action="synthesize"),
        ],
    )
    llm = _RecordingFallbackLLM(plan)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=mock_api_app), base_url="http://testserver"
    ) as ctrl:
        await ctrl.post("/_faults", json={"status": 503})
        try:
            res = await AgentRuntime(
                retrieval_service=retrieval,
                mcp_client=_mcp_client(transport, max_retries=1),
                llm_service=llm,
            ).run(
                request_id="req-retry",
                tenant_id="acme",
                session_id="retry-s",
                query="Refund TKT-1001",
            )
        finally:
            await ctrl.delete("/_faults")

    assert res.status in {"completed", "abstained"} and res.pending_action is None
    assert all(path != "/refunds/draft" for _, path in transport.requests)
    assert any(t.state == "ERROR" and not t.success for t in res.traces)
    assert llm.synth_messages and "<untrusted_tool_output" in llm.synth_messages[0]
    assert "503" in llm.synth_messages[0] or '"ok": false' in llm.synth_messages[0].lower()
