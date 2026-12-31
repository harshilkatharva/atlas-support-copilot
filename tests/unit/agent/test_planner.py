"""Blind unit tests for agent.planner (AgentPlanner)."""

from __future__ import annotations

import logging
from typing import Any

import pytest
from pydantic import BaseModel

from agent import AgentPlanner
from agent.models import ExecutionPlan, PlanStep
from gateway.exceptions import ToolValidationError
from gateway.llm.manager import LLMProviderManager
from gateway.llm.models import ChatMessage, LLMResponse, LLMUsage
from gateway.observability import ObservabilityEvent
from mcp_server.client import MCPToolSpec
from memory.models import MemoryMessage
from tests.unit.agent.conftest import DummyLLMProvider


class _StubPlannerLLM(LLMProviderManager):
    def __init__(self, plan: ExecutionPlan) -> None:
        super().__init__(provider=DummyLLMProvider())
        self._plan = plan
        self.calls: list[dict[str, Any]] = []

    async def complete(
        self,
        messages: list[ChatMessage],
        *,
        provider: str | None = None,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        response_schema: type[BaseModel] | None = None,
    ) -> LLMResponse:
        del provider, model, temperature, max_tokens
        self.calls.append({"messages": list(messages), "response_schema": response_schema})
        return LLMResponse(
            content=self._plan.model_dump_json(),
            model="gemini-3.5-flash-lite",
            provider="google",
            usage=LLMUsage(
                prompt_tokens=75, completion_tokens=35, total_tokens=110, cost_usd=0.00002
            ),
            latency_ms=3.0,
            parsed=self._plan,
        )


def _sample_tools() -> list[MCPToolSpec]:
    return [
        MCPToolSpec(name="get_ticket", description="Fetch ticket", input_schema={"type": "object"}),
        MCPToolSpec(
            name="get_order_status", description="Fetch order", input_schema={"type": "object"}
        ),
    ]


async def test_planner_validates_tools_logs_plan_and_forwards_summary(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AgentPlanner validates tool_name against available_tools, forwards summary, and logs AGENT_PLAN_CREATED."""
    plan = ExecutionPlan(
        intent="tool_lookup",
        steps=[
            PlanStep(step_id=1, action="retrieve_kb", kb_query="refund"),
            PlanStep(
                step_id=2,
                action="call_mcp_tool",
                tool_name="get_ticket",
                tool_args={"tenant_id": "acme", "ticket_id": "TKT-1001"},
            ),
            PlanStep(step_id=3, action="synthesize"),
        ],
    )
    llm = _StubPlannerLLM(plan)
    planner = AgentPlanner(llm_service=llm)

    with caplog.at_level(logging.INFO):
        out_plan, usage = await planner.create_plan(
            request_id="req-p1",
            tenant_id="acme",
            query="Check TKT-1001",
            available_tools=_sample_tools(),
            session_summary="Prior Pro Monthly context.",
        )

    assert out_plan == plan
    assert usage.total_tokens == 110
    assert llm.calls[0]["response_schema"] is ExecutionPlan
    assert "Prior Pro Monthly context." in "\n".join(m.content for m in llm.calls[0]["messages"])
    plan_ev = ObservabilityEvent.AGENT_PLAN_CREATED
    assert any(
        getattr(rec, "event", None) in {plan_ev, plan_ev.value}
        and getattr(rec, "request_id", None) == "req-p1"
        for rec in caplog.records
    )


async def test_planner_allows_non_tool_steps_and_custom_future_tools() -> None:
    """Non-tool steps allow empty available_tools, and custom tools pass when listed."""
    clarify = ExecutionPlan(
        intent="needs_clarification",
        steps=[PlanStep(step_id=1, action="ask_user", question="Order ID?")],
    )
    out_clarify, _ = await AgentPlanner(llm_service=_StubPlannerLLM(clarify)).create_plan(
        request_id="req-p2",
        tenant_id="acme",
        query="Need a refund",
        available_tools=[],
    )
    assert out_clarify.steps[0].tool_name is None

    custom_spec = MCPToolSpec(
        name="lookup_invoice", description="Invoice", input_schema={"type": "object"}
    )
    custom_plan = ExecutionPlan(
        intent="tool_lookup",
        steps=[
            PlanStep(
                step_id=1,
                action="call_mcp_tool",
                tool_name="lookup_invoice",
                tool_args={"tenant_id": "acme"},
            )
        ],
    )
    out_custom, _ = await AgentPlanner(llm_service=_StubPlannerLLM(custom_plan)).create_plan(
        request_id="req-p3",
        tenant_id="acme",
        query="Check INV-1",
        available_tools=[custom_spec],
    )
    assert out_custom.steps[0].tool_name == "lookup_invoice"


@pytest.mark.parametrize(
    ("action", "tool_name"),
    [
        ("call_mcp_tool", None),
        ("call_mcp_tool", "   "),
        ("call_mcp_tool", "unlisted_tool"),
        ("request_approval", None),
        ("request_approval", "draft_refund"),
    ],
)
async def test_planner_rejects_missing_or_unavailable_tool_names(
    action: str,
    tool_name: str | None,
) -> None:
    """AgentPlanner raises ToolValidationError when tool steps reference missing or unlisted tools."""
    bad_plan = ExecutionPlan(
        intent="tool_lookup",
        steps=[PlanStep.model_validate({"step_id": 1, "action": action, "tool_name": tool_name})],
    )
    with pytest.raises(ToolValidationError):
        await AgentPlanner(llm_service=_StubPlannerLLM(bad_plan)).create_plan(
            request_id="req-p-bad",
            tenant_id="acme",
            query="Run tool",
            available_tools=_sample_tools(),
        )


async def test_planner_propagates_uncompacted_user_and_assistant_messages() -> None:
    """AgentPlanner sends uncompacted user/assistant turns in order and filters system/tool roles."""
    plan = ExecutionPlan(
        intent="tool_lookup",
        steps=[
            PlanStep(
                step_id=1,
                action="call_mcp_tool",
                tool_name="get_order_status",
                tool_args={"tenant_id": "acme", "order_id": "ORD-3002"},
            ),
            PlanStep(step_id=2, action="synthesize"),
        ],
    )
    llm = _StubPlannerLLM(plan)
    planner = AgentPlanner(llm_service=llm)

    await planner.create_plan(
        request_id="req-p-hist",
        tenant_id="acme",
        query="today is 2026-12-07",
        available_tools=_sample_tools(),
        session_summary="",
        session_messages=[
            MemoryMessage(role="user", content="Check ORD-3002"),
            MemoryMessage(role="assistant", content="ORD-3002 is $199"),
            MemoryMessage(role="system", content="skip"),
            MemoryMessage(role="tool", content="skip"),
        ],
    )

    msgs: list[ChatMessage] = llm.calls[0]["messages"]
    assert [m.role for m in msgs] == ["system", "user", "assistant", "user"]
    assert msgs[1].content == "Check ORD-3002"
    assert msgs[2].content == "ORD-3002 is $199"
    assert "today is 2026-12-07" in msgs[3].content
    assert all("skip" not in m.content for m in msgs)
