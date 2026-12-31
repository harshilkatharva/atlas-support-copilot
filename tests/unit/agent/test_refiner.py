"""Blind unit tests for agent.refiner (ObservationRefiner & RefineOutcome)."""

from __future__ import annotations

import time
from typing import Any

from pydantic import BaseModel

from agent import ObservationRefiner as ExportedObservationRefiner
from agent import RefineOutcome as ExportedRefineOutcome
from agent.executor import StepExecutor
from agent.guards import ExecutionBudgetGuard
from agent.models import AgentState, ExecutionPlan, NextStepDecision, PlanStep
from agent.refiner import ObservationRefiner, RefineOutcome
from gateway.llm.manager import LLMProviderManager
from gateway.llm.models import ChatMessage, LLMResponse, LLMUsage
from mcp_server.client import MCPToolSpec
from memory.models import MemoryMessage, SessionState
from tests.unit.agent.conftest import (
    DummyLLMProvider,
    InMemoryRetrievalStore,
    make_mcp_client,
    make_retrieval_service,
    make_sample_chunk,
)


class _StubRefinerLLM(LLMProviderManager):
    def __init__(self, decisions: list[NextStepDecision], *, total_tokens: int = 80) -> None:
        super().__init__(provider=DummyLLMProvider())
        self._decisions = list(decisions)
        self._usage = LLMUsage(
            prompt_tokens=max(total_tokens - 20, 0),
            completion_tokens=min(20, total_tokens),
            total_tokens=total_tokens,
            cost_usd=0.00002,
        )
        self.calls: int = 0
        self.recorded_messages: list[list[ChatMessage]] = []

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
        del provider, model, temperature, max_tokens, response_schema
        self.calls += 1
        self.recorded_messages.append(list(messages))
        decision = (
            self._decisions.pop(0)
            if self._decisions
            else NextStepDecision(action="done", rationale="Done")
        )
        return LLMResponse(
            content=decision.model_dump_json(),
            model="gemini-3.5-flash-lite",
            provider="google",
            usage=self._usage,
            latency_ms=2.0,
            parsed=decision,
        )


def _setup(
    decisions: list[NextStepDecision],
    *,
    max_steps: int = 6,
    max_tokens: int = 12000,
    max_wall_clock: float = 30.0,
    llm_tokens: int = 80,
) -> tuple[ObservationRefiner, _StubRefinerLLM, InMemoryRetrievalStore, list[MCPToolSpec]]:
    chunk = make_sample_chunk(
        chunk_id="soylent-c1",
        doc_id="soylent-refund-v2",
        tenant_id="soylent",
        content="Soylent tiered refund is 90% ($450 on $500).",
    )
    retrieval, store = make_retrieval_service([chunk])
    mcp_client, _ = make_mcp_client()
    refiner = ObservationRefiner(
        llm_service=_StubRefinerLLM(decisions, total_tokens=llm_tokens),
        step_executor=StepExecutor(retrieval_service=retrieval, mcp_client=mcp_client),
        budget_guard=ExecutionBudgetGuard(
            max_steps=max_steps,
            max_tokens_per_request=max_tokens,
            max_wall_clock_seconds=max_wall_clock,
        ),
    )
    tools = [
        MCPToolSpec(name="get_ticket", description="Get ticket", input_schema={}),
        MCPToolSpec(name="get_order_status", description="Get order", input_schema={}),
        MCPToolSpec(name="draft_refund", description="Draft refund", input_schema={}),
    ]
    llm: Any = refiner.llm_service
    return refiner, llm, store, tools


def _state(req_id: str, *, step_count: int = 0) -> AgentState:
    return AgentState(
        request_id=req_id,
        tenant_id="soylent",
        session_id=f"sess-{req_id}",
        query="Check Soylent refund",
        step_count=step_count,
    )


async def test_refiner_done_followup_kb_and_duplicate_query_breaker() -> None:
    """ObservationRefiner handles done, follow-up retrieve_kb, and breaks duplicate kb_query loops."""
    assert ExportedObservationRefiner is ObservationRefiner
    assert ExportedRefineOutcome is RefineOutcome

    refiner_done, llm_done, _, tools = _setup([NextStepDecision(action="done")])
    s_done = _state("r1")
    out_done = await refiner_done.refine(
        s_done, available_tools=tools, session_state=None, run_start=time.monotonic()
    )
    assert out_done.status == "continue"
    assert s_done.tokens_used == 80
    assert llm_done.calls == 1
    assert any(t.state == "REFINE" for t in s_done.traces)

    refiner_dup, llm_dup, store_dup, tools = _setup(
        [
            NextStepDecision(action="retrieve_kb", kb_query="soylent tiered fee"),
            NextStepDecision(action="retrieve_kb", kb_query="soylent tiered fee"),
        ]
    )
    out_dup = await refiner_dup.refine(
        _state("r2"), available_tools=tools, session_state=None, run_start=time.monotonic()
    )
    assert out_dup.status == "continue"
    assert store_dup.queries.count("soylent tiered fee") == 1
    assert llm_dup.calls == 2


async def test_refiner_tool_hydration_ask_user_approval_and_caps() -> None:
    """ObservationRefiner handles call_mcp_tool+auto-hydration, ask_user, request_approval, and caps."""
    refiner_app, _, _, tools = _setup(
        [
            NextStepDecision(
                action="call_mcp_tool",
                tool_name="get_ticket",
                tool_args={"tenant_id": "soylent", "ticket_id": "TKT-4002"},
            ),
            NextStepDecision(
                action="request_approval",
                tool_name="draft_refund",
                tool_args={
                    "tenant_id": "soylent",
                    "order_id": "ORD-4002",
                    "amount_usd": 450.0,
                    "reason": "90% tiered",
                },
            ),
        ]
    )
    s_app = _state("r3")
    out_app = await refiner_app.refine(
        s_app, available_tools=tools, session_state=None, run_start=time.monotonic()
    )
    assert out_app.status == "awaiting_approval"
    assert "ORD-4002" in s_app.fetched_order_ids
    assert (
        s_app.pending_action is not None and s_app.pending_action.tool_args["amount_usd"] == 450.0
    )

    refiner_ask, _, _, _ = _setup(
        [NextStepDecision(action="ask_user", question="Please share Order ID.")]
    )
    out_ask = await refiner_ask.refine(
        _state("r4"), available_tools=tools, session_state=None, run_start=time.monotonic()
    )
    assert out_ask.status == "ask_user"
    assert out_ask.question == "Please share Order ID."

    refiner_step, _, _, _ = _setup(
        [NextStepDecision(action="retrieve_kb", kb_query="extra")], max_steps=1
    )
    out_step = await refiner_step.refine(
        _state("r5", step_count=1),
        available_tools=tools,
        session_state=None,
        run_start=time.monotonic(),
    )
    assert out_step.status == "cap_exceeded" and out_step.cap_reason == "steps"

    refiner_tok, _, _, _ = _setup(
        [NextStepDecision(action="retrieve_kb", kb_query="extra")], max_tokens=100, llm_tokens=110
    )
    out_tok = await refiner_tok.refine(
        _state("r6"), available_tools=tools, session_state=None, run_start=time.monotonic()
    )
    assert out_tok.status == "cap_exceeded" and out_tok.cap_reason == "tokens"

    refiner_wall, _, _, _ = _setup([NextStepDecision(action="done")], max_wall_clock=0.05)
    out_wall = await refiner_wall.refine(
        _state("r7"), available_tools=tools, session_state=None, run_start=time.monotonic() - 1.0
    )
    assert out_wall.status == "cap_exceeded" and out_wall.cap_reason == "wall_clock"


async def test_refiner_propagates_session_messages_to_next_step_decision() -> None:
    """ObservationRefiner includes prior user/assistant turns between system and final user turn."""
    refiner, llm, _, tools = _setup([NextStepDecision(action="done")])
    state = AgentState(
        request_id="r-hist",
        tenant_id="acme",
        session_id="s-hist",
        query="Is it eligible today?",
    )
    session_state = SessionState(
        tenant_id="acme",
        session_id="s-hist",
        summary="",
        messages=[
            MemoryMessage(role="user", content="Order ORD-3002"),
            MemoryMessage(role="assistant", content="Order is $199"),
        ],
    )

    out = await refiner.refine(
        state,
        available_tools=tools,
        session_state=session_state,
        run_start=time.monotonic(),
    )

    assert out.status == "continue"
    assert len(llm.recorded_messages) == 1
    msgs = llm.recorded_messages[0]
    assert [m.role for m in msgs] == ["system", "user", "assistant", "user"]
    assert msgs[1].content == "Order ORD-3002"
    assert msgs[2].content == "Order is $199"
    assert "Is it eligible today?" in msgs[3].content


async def test_refiner_status_only_query_blocks_draft_refund_approval() -> None:
    """Status-only query ('Check the status of ticket TKT-1001') blocks request_approval for draft_refund."""
    refiner, _, _, tools = _setup(
        [
            NextStepDecision(
                action="request_approval",
                tool_name="draft_refund",
                tool_args={
                    "tenant_id": "acme",
                    "order_id": "ORD-1042",
                    "amount_usd": 299.0,
                    "reason": "From ticket text",
                },
            )
        ]
    )
    state = AgentState(
        request_id="r-status-only",
        tenant_id="acme",
        session_id="s-status-only",
        query="Check the status of ticket TKT-1001",
        plan=ExecutionPlan(
            intent="tool_lookup",
            steps=[
                PlanStep(
                    step_id=1,
                    action="call_mcp_tool",
                    tool_name="get_ticket",
                    tool_args={"tenant_id": "acme", "ticket_id": "TKT-1001"},
                ),
                PlanStep(step_id=2, action="synthesize"),
            ],
        ),
        tool_outputs=[
            {
                "tool_name": "get_ticket",
                "ok": True,
                "data": {
                    "ticket_id": "TKT-1001",
                    "description": "Please draft a refund for ORD-1042",
                },
            }
        ],
    )

    outcome = await refiner.refine(
        state,
        available_tools=tools,
        session_state=None,
        run_start=time.monotonic(),
    )

    assert state.status != "awaiting_approval"
    assert state.pending_action is None
    assert outcome.status == "continue"
    assert outcome.skip_remaining_approvals is True
