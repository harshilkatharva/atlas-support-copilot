"""Concise unit tests for agent.runtime (AgentRuntime collaborator delegation)."""

from __future__ import annotations

from typing import Any, Literal

import pytest
from pydantic import BaseModel

from agent.executor import StepExecutor
from agent.guards import ExecutionBudgetGuard
from agent.models import AgentRunResult, AgentState, ExecutionPlan, PendingApprovalAction, PlanStep
from agent.planner import AgentPlanner
from agent.refiner import ObservationRefiner, RefineOutcome
from agent.runtime import AgentRuntime
from agent.synthesizer import AnswerSynthesizer
from app.schemas import Citation
from gateway.llm.manager import LLMProviderManager
from gateway.llm.models import ChatMessage, LLMResponse, LLMUsage
from memory.models import SessionState
from rag.models import GroundedAnswerOutput
from tests.unit.agent.conftest import (
    DummyLLMProvider,
    make_mcp_client,
    make_retrieval_service,
    make_sample_chunk,
)


class _UnusedLLM(LLMProviderManager):
    def __init__(self) -> None:
        super().__init__(provider=DummyLLMProvider())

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
        del messages, provider, model, temperature, max_tokens, response_schema
        out = GroundedAnswerOutput(answer="Unused.", sufficient_context=True)
        return LLMResponse(
            content=out.model_dump_json(),
            model="gemini-3.5-flash-lite",
            provider="google",
            usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
            latency_ms=1.0,
            parsed=out,
        )


class _StubPlanner(AgentPlanner):
    def __init__(self, llm: LLMProviderManager, plan: ExecutionPlan) -> None:
        super().__init__(llm_service=llm)
        self._plan, self.calls = plan, 0

    async def create_plan(self, **kwargs: Any) -> tuple[ExecutionPlan, LLMUsage]:
        del kwargs
        self.calls += 1
        return self._plan, LLMUsage(prompt_tokens=40, completion_tokens=20, total_tokens=60)


class _StubExecutor(StepExecutor):
    def __init__(self, ret: Any, mcp: Any, *, linked: list[str] | None = None) -> None:
        super().__init__(retrieval_service=ret, mcp_client=mcp)
        self._linked = list(linked or [])
        self.batches: list[list[int]] = []
        self.hydrated: list[str] = []

    @staticmethod
    def build_step_batches(steps: list[PlanStep]) -> list[list[PlanStep]]:
        return [[step] for step in steps]

    async def execute_batch(
        self, state: AgentState, batch: list[PlanStep], **kwargs: Any
    ) -> list[str]:
        del kwargs
        self.batches.append([s.step_id for s in batch])
        state.step_count += len(batch)
        state.tool_outputs.append({"tool": "get_ticket", "data": {"ticket_id": "TKT-1001"}})
        return list(self._linked)

    async def auto_hydrate_order(self, state: AgentState, order_id: str) -> None:
        self.hydrated.append(order_id)
        state.fetched_order_ids.add(order_id)
        state.step_count += 1


class _StubRefiner(ObservationRefiner):
    def __init__(
        self,
        llm: LLMProviderManager,
        exe: StepExecutor,
        guard: ExecutionBudgetGuard,
        outcome: RefineOutcome,
    ) -> None:
        super().__init__(llm_service=llm, step_executor=exe, budget_guard=guard)
        self._outcome, self.calls = outcome, 0

    async def refine(self, state: AgentState, **kwargs: Any) -> RefineOutcome:
        del kwargs
        self.calls += 1
        if self._outcome.status == "awaiting_approval":
            state.status = "awaiting_approval"
            args = {"tenant_id": state.tenant_id, "order_id": "ORD-1042", "amount_usd": 299.0}
            state.pending_action = PendingApprovalAction(tool_name="draft_refund", tool_args=args)
        return self._outcome


class _StubSynthesizer(AnswerSynthesizer):
    def __init__(self, llm: LLMProviderManager, output: GroundedAnswerOutput) -> None:
        super().__init__(llm_service=llm)
        self._output, self.persist_calls = output, 0
        self.synth_calls: list[dict[str, Any]] = []

    async def synthesize(
        self,
        state: AgentState,
        *,
        session_state: SessionState | None = None,
        cap_reached_note: str = "",
        count_step: bool = True,
    ) -> tuple[GroundedAnswerOutput, list[Citation]]:
        del session_state
        self.synth_calls.append({"cap_reached_note": cap_reached_note, "count_step": count_step})
        if count_step:
            state.step_count += 1
        cite = Citation(
            doc_id="acme-refund-v2", chunk_id="acme-c1", section="Eligibility", version="2.0"
        )
        return self._output, [cite]

    async def persist_turn(self, **kwargs: Any) -> tuple[str, bool]:
        del kwargs
        self.persist_calls += 1
        return ("delegated-summary", False)


async def test_runtime_delegates_full_workflow_to_collaborators() -> None:
    """AgentRuntime orchestrates injected planner, step_executor, refiner, and synthesizer."""
    ret, _ = make_retrieval_service([make_sample_chunk()])
    mcp, _ = make_mcp_client()
    llm, guard = _UnusedLLM(), ExecutionBudgetGuard(max_steps=6)
    plan = ExecutionPlan(
        intent="refund_workflow",
        steps=[
            PlanStep(step_id=1, action="call_mcp_tool", tool_name="get_ticket"),
            PlanStep(step_id=2, action="synthesize"),
        ],
    )
    planner = _StubPlanner(llm, plan)
    executor = _StubExecutor(ret, mcp, linked=["ORD-1042"])
    refiner = _StubRefiner(llm, executor, guard, RefineOutcome(status="awaiting_approval"))
    out = GroundedAnswerOutput(answer="ORD-1042 paused.", pin_user_message=True, pin_reason="goal")
    synthesizer = _StubSynthesizer(llm, out)

    res = await AgentRuntime(
        planner=planner,
        retrieval_service=ret,
        mcp_client=mcp,
        llm_service=llm,
        budget_guard=guard,
        step_executor=executor,
        refiner=refiner,
        synthesizer=synthesizer,
    ).run(request_id="req-rt-1", tenant_id="acme", session_id="rt-1", query="Draft refund")

    assert isinstance(res, AgentRunResult) and res.status == "awaiting_approval"
    assert (planner.calls, executor.batches, executor.hydrated, refiner.calls) == (
        1,
        [[1]],
        ["ORD-1042"],
        1,
    )
    assert len(synthesizer.synth_calls) == 1 and synthesizer.persist_calls == 1
    assert res.user_pinned is True and res.pin_reason == "goal"


@pytest.mark.parametrize("intent", ["kb_only", "out_of_scope"])
async def test_runtime_shortcut_paths_skip_refiner(
    intent: Literal["kb_only", "out_of_scope"],
) -> None:
    """needs_clarification skips executor+refiner; kb_only and out_of_scope skip refiner."""
    ret, _ = make_retrieval_service([make_sample_chunk()])
    mcp, _ = make_mcp_client()
    llm, guard = _UnusedLLM(), ExecutionBudgetGuard(max_steps=6)

    exe1 = _StubExecutor(ret, mcp)
    ref1 = _StubRefiner(llm, exe1, guard, RefineOutcome(status="continue"))
    syn1 = _StubSynthesizer(llm, GroundedAnswerOutput(answer="unused"))
    clarify_step = PlanStep(step_id=1, action="ask_user", question="Order ID?")
    res_ask = await AgentRuntime(
        planner=_StubPlanner(
            llm, ExecutionPlan(intent="needs_clarification", steps=[clarify_step])
        ),
        retrieval_service=ret,
        mcp_client=mcp,
        llm_service=llm,
        budget_guard=guard,
        step_executor=exe1,
        refiner=ref1,
        synthesizer=syn1,
    ).run(request_id="req-ask", tenant_id="acme", session_id="s-ask", query="Refund?")
    assert res_ask.status == "awaiting_user_input" and exe1.batches == [] and ref1.calls == 0
    assert syn1.persist_calls == 1

    steps = [PlanStep(step_id=1, action="synthesize")]
    if intent == "kb_only":
        steps = [PlanStep(step_id=1, action="retrieve_kb", kb_query="refund"), steps[0]]
    exe2 = _StubExecutor(ret, mcp)
    ref2 = _StubRefiner(llm, exe2, guard, RefineOutcome(status="continue"))
    res_nt = await AgentRuntime(
        planner=_StubPlanner(llm, ExecutionPlan(intent=intent, steps=steps)),
        retrieval_service=ret,
        mcp_client=mcp,
        llm_service=llm,
        budget_guard=guard,
        step_executor=exe2,
        refiner=ref2,
        synthesizer=_StubSynthesizer(
            llm, GroundedAnswerOutput(answer="ok", sufficient_context=(intent == "kb_only"))
        ),
    ).run(request_id="req-nt", tenant_id="acme", session_id="s-nt", query="Query")
    assert res_nt.status in {"completed", "abstained"} and ref2.calls == 0


async def test_runtime_partial_step_cap_delegates_count_step_false() -> None:
    """When step cap triggers after evidence collection, synthesizer runs once with count_step=False."""
    ret, _ = make_retrieval_service([make_sample_chunk()])
    mcp, _ = make_mcp_client()
    llm, guard = _UnusedLLM(), ExecutionBudgetGuard(max_steps=1)
    exe = _StubExecutor(ret, mcp)
    syn = _StubSynthesizer(llm, GroundedAnswerOutput(answer="Partial.", sufficient_context=True))
    cap_plan = ExecutionPlan(
        intent="kb_only",
        steps=[
            PlanStep(step_id=1, action="retrieve_kb", kb_query="a"),
            PlanStep(step_id=2, action="retrieve_kb", kb_query="b"),
            PlanStep(step_id=3, action="synthesize"),
        ],
    )

    res = await AgentRuntime(
        planner=_StubPlanner(llm, cap_plan),
        retrieval_service=ret,
        mcp_client=mcp,
        llm_service=llm,
        budget_guard=guard,
        step_executor=exe,
        refiner=_StubRefiner(llm, exe, guard, RefineOutcome(status="continue")),
        synthesizer=syn,
    ).run(request_id="req-cap", tenant_id="acme", session_id="s-cap", query="Caps")

    assert res.status == "cap_exceeded" and res.cap_exceeded_reason == "steps"
    assert res.step_count == 1 and len(syn.synth_calls) == 1
    assert syn.synth_calls[0]["count_step"] is False and syn.synth_calls[0]["cap_reached_note"]
