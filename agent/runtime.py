"""Thin async state-machine orchestrator composing planner, guards, executor, refiner, and synthesizer."""

from __future__ import annotations

import logging
import time
from typing import Any, Literal

from agent.executor import StepExecutor
from agent.guards import ExecutionBudgetGuard
from agent.models import (
    AgentRunResult,
    AgentState,
    AgentStepTrace,
    ExecutionPlan,
    PlanStep,
    ReflectionTrace,
)
from agent.planner import AgentPlanner
from agent.refiner import ObservationRefiner
from agent.reflector import EvidenceReflector
from agent.synthesizer import AnswerSynthesizer
from app.schemas import Citation
from gateway.observability import ObservabilityEvent, get_logger, safe_log
from mcp_server.client import MCPToolClient
from memory.models import SessionState
from prompts.manager import PromptTemplateManager

_logger = get_logger("atlas.agent.runtime")
_REFINABLE_INTENTS = frozenset({"tool_lookup", "refund_workflow"})
_READ_PHASE_ACTIONS = frozenset({"retrieve_kb", "call_mcp_tool", "ask_user"})


class AgentRuntime:
    """Orchestrates `PLAN -> ACT -> REFINE -> APPROVAL_GATE -> SYNTHESIZE` via SOLID collaborators."""

    def __init__(
        self,
        *,
        planner: AgentPlanner | None = None,
        retrieval_service: Any,
        mcp_client: MCPToolClient,
        llm_service: Any,
        memory_manager: Any = None,
        prompt_manager: PromptTemplateManager | None = None,
        max_steps: int | None = None,
        max_tokens_per_request: int | None = None,
        max_wall_clock_seconds: float | None = None,
        budget_guard: ExecutionBudgetGuard | None = None,
        step_executor: StepExecutor | None = None,
        refiner: ObservationRefiner | None = None,
        synthesizer: AnswerSynthesizer | None = None,
        reflector: EvidenceReflector | None = None,
    ) -> None:
        self.prompt_manager = prompt_manager or PromptTemplateManager()
        self.retrieval_service = retrieval_service
        self.mcp_client = mcp_client
        self.llm_service = llm_service
        self.memory_manager = memory_manager

        self.budget_guard = budget_guard or ExecutionBudgetGuard(
            max_steps=max_steps,
            max_tokens_per_request=max_tokens_per_request,
            max_wall_clock_seconds=max_wall_clock_seconds,
        )
        self.max_steps = self.budget_guard.max_steps
        self.max_tokens_per_request = self.budget_guard.max_tokens_per_request
        self.max_wall_clock_seconds = self.budget_guard.max_wall_clock_seconds

        self.planner = planner or AgentPlanner(
            llm_service=llm_service,
            prompt_manager=self.prompt_manager,
        )
        self.step_executor = step_executor or StepExecutor(
            retrieval_service=retrieval_service,
            mcp_client=mcp_client,
        )
        self.refiner = refiner or ObservationRefiner(
            llm_service=llm_service,
            step_executor=self.step_executor,
            budget_guard=self.budget_guard,
            prompt_manager=self.prompt_manager,
        )
        self.synthesizer = synthesizer or AnswerSynthesizer(
            llm_service=llm_service,
            memory_manager=memory_manager,
            prompt_manager=self.prompt_manager,
        )
        self.reflector = reflector

    @staticmethod
    def _should_refine(state: AgentState, plan: ExecutionPlan) -> bool:
        return (
            plan.intent in _REFINABLE_INTENTS
            and not state.validation_failed
            and state.status != "awaiting_approval"
        )

    @staticmethod
    def _resolve_final_status(
        state: AgentState,
        *,
        abstained: bool,
    ) -> tuple[
        Literal[
            "completed",
            "awaiting_approval",
            "awaiting_user_input",
            "cap_exceeded",
            "abstained",
            "failed",
        ],
        bool,
    ]:
        if state.status == "awaiting_approval" and state.pending_action is not None:
            return "awaiting_approval", False
        if state.validation_failed and abstained:
            return "failed", abstained
        if abstained:
            return "abstained", abstained
        return "completed", abstained

    async def _finish_cap_exceeded(
        self,
        state: AgentState,
        reason: Literal["steps", "tokens", "wall_clock"],
        run_start: float,
        *,
        session_state: SessionState | None,
        record: bool = True,
    ) -> AgentRunResult:
        if record:
            self.budget_guard.record_cap_exceeded(state, reason, run_start)

        session_summary = session_state.summary if session_state is not None else ""
        compacted = False
        answer = f"Execution stopped early because the per-request {reason} safety cap was reached."
        citations: list[Citation] = []
        abstained = False
        user_pinned = False
        pin_reason = ""

        if self.budget_guard.can_partial_synthesize(state, reason, run_start):
            cap_note = (
                f"Execution reached the maximum step cap ({self.budget_guard.max_steps} steps) before "
                "all checks completed. Answer honestly based ONLY on the retrieved evidence "
                "and tool outputs already gathered, and clearly note what remains unverified."
            )
            parsed_output, citations = await self.synthesizer.synthesize(
                state,
                session_state=session_state,
                cap_reached_note=cap_note,
                count_step=False,
            )
            answer = parsed_output.answer
            abstained = not parsed_output.sufficient_context
            user_pinned = parsed_output.pin_user_message
            pin_reason = parsed_output.pin_reason
            session_summary, compacted = await self.synthesizer.persist_turn(
                tenant_id=state.tenant_id,
                session_id=state.session_id,
                query=state.query,
                answer_text=answer,
                parsed=parsed_output,
            )

        return AgentRunResult(
            request_id=state.request_id,
            tenant_id=state.tenant_id,
            session_id=state.session_id,
            answer=answer,
            citations=citations,
            abstained=abstained,
            status="cap_exceeded",
            cap_exceeded_reason=reason,
            plan=state.plan,
            pending_action=state.pending_action,
            traces=state.traces,
            retrieved_results=list(state.retrieved_results),
            tool_outputs=list(state.tool_outputs),
            step_count=state.step_count,
            tokens_used=state.tokens_used,
            cost_usd=round(state.cost_usd, 8),
            latency_ms=round((time.monotonic() - run_start) * 1000, 2),
            degraded_to_sparse=state.degraded_to_sparse,
            user_pinned=user_pinned,
            pin_reason=pin_reason,
            session_summary=session_summary,
            compacted=compacted,
            reflection=None,
        )

    async def _finish_ask_user(
        self,
        state: AgentState,
        question: str,
        run_start: float,
    ) -> AgentRunResult:
        clean_question = question.strip() or (
            "Please share your Order ID or Ticket ID so I can check your request."
        )
        state.step_count += 1
        state.status = "awaiting_user_input"
        state.traces.append(
            AgentStepTrace(
                step_number=state.step_count,
                state="ASK_USER",
                action="ask_user",
                detail=clean_question,
                success=True,
            )
        )
        session_summary, compacted = await self.synthesizer.persist_turn(
            tenant_id=state.tenant_id,
            session_id=state.session_id,
            query=state.query,
            answer_text=clean_question,
            parsed=None,
        )
        latency_ms = round((time.monotonic() - run_start) * 1000, 2)
        safe_log(
            _logger,
            logging.INFO,
            "Paused agent run awaiting user input",
            event=ObservabilityEvent.AGENT_RUN_COMPLETE,
            request_id=state.request_id,
            tenant_id=state.tenant_id,
            session_id=state.session_id,
            status="awaiting_user_input",
            step_count=state.step_count,
            tokens_used=state.tokens_used,
            cost_usd=round(state.cost_usd, 8),
            latency_ms=latency_ms,
        )
        return AgentRunResult(
            request_id=state.request_id,
            tenant_id=state.tenant_id,
            session_id=state.session_id,
            answer=clean_question,
            citations=[],
            abstained=False,
            status="awaiting_user_input",
            plan=state.plan,
            pending_action=None,
            traces=state.traces,
            retrieved_results=list(state.retrieved_results),
            tool_outputs=list(state.tool_outputs),
            step_count=state.step_count,
            tokens_used=state.tokens_used,
            cost_usd=round(state.cost_usd, 8),
            latency_ms=latency_ms,
            degraded_to_sparse=state.degraded_to_sparse,
            session_summary=session_summary,
            compacted=compacted,
            reflection=None,
        )

    async def _execute_planned_reads(
        self,
        state: AgentState,
        batches: list[list[PlanStep]],
        *,
        session_state: SessionState | None,
        run_start: float,
        top_k: int,
        search_mode: Literal["dense", "sparse", "hybrid"],
        include_superseded: bool,
    ) -> AgentRunResult | None:
        for batch in batches:
            lead = batch[0]
            if lead.action == "ask_user":
                return await self._finish_ask_user(
                    state,
                    lead.question or lead.rationale,
                    run_start,
                )

            cap_reason = self.budget_guard.check_cap(state, run_start, pending_steps=len(batch))
            if cap_reason is not None:
                return await self._finish_cap_exceeded(
                    state,
                    cap_reason,
                    run_start,
                    session_state=session_state,
                )

            linked_orders = await self.step_executor.execute_batch(
                state,
                batch,
                top_k=top_k,
                search_mode=search_mode,
                include_superseded=include_superseded,
            )
            for order_id in linked_orders:
                if order_id in state.fetched_order_ids:
                    continue
                hyd_cap = self.budget_guard.check_cap(state, run_start, pending_steps=1)
                if hyd_cap is not None:
                    return await self._finish_cap_exceeded(
                        state,
                        hyd_cap,
                        run_start,
                        session_state=session_state,
                    )
                await self.step_executor.auto_hydrate_order(state, order_id)
        return None

    async def _run_refine_phase(
        self,
        state: AgentState,
        *,
        available_tools: list[Any],
        session_state: SessionState | None,
        run_start: float,
        top_k: int,
        search_mode: Literal["dense", "sparse", "hybrid"],
        include_superseded: bool,
    ) -> AgentRunResult | None:
        outcome = await self.refiner.refine(
            state,
            available_tools=available_tools,
            session_state=session_state,
            run_start=run_start,
            top_k=top_k,
            search_mode=search_mode,
            include_superseded=include_superseded,
        )
        if outcome.status == "ask_user":
            return await self._finish_ask_user(state, outcome.question, run_start)
        if outcome.status == "cap_exceeded":
            return await self._finish_cap_exceeded(
                state,
                outcome.cap_reason or "steps",
                run_start,
                session_state=session_state,
                record=False,
            )
        return None

    async def _execute_planned_approvals(
        self,
        state: AgentState,
        approval_batches: list[list[PlanStep]],
        *,
        session_state: SessionState | None,
        run_start: float,
        top_k: int,
        search_mode: Literal["dense", "sparse", "hybrid"],
        include_superseded: bool,
    ) -> AgentRunResult | None:
        for batch in approval_batches:
            if state.status == "awaiting_approval":
                return None
            cap_reason = self.budget_guard.check_cap(state, run_start, pending_steps=len(batch))
            if cap_reason is not None:
                return await self._finish_cap_exceeded(
                    state,
                    cap_reason,
                    run_start,
                    session_state=session_state,
                )
            await self.step_executor.execute_batch(
                state,
                batch,
                top_k=top_k,
                search_mode=search_mode,
                include_superseded=include_superseded,
            )
        return None

    async def _synthesize_and_finalize(
        self,
        state: AgentState,
        *,
        session_state: SessionState | None,
        run_start: float,
    ) -> AgentRunResult:
        cap_reason = self.budget_guard.check_cap(state, run_start, pending_steps=1)
        if cap_reason is not None:
            return await self._finish_cap_exceeded(
                state,
                cap_reason,
                run_start,
                session_state=session_state,
            )

        parsed_output, citations = await self.synthesizer.synthesize(
            state,
            session_state=session_state,
        )
        reflection_trace: ReflectionTrace | None = None
        if self.reflector is not None:
            parsed_output, citations, reflection_trace = await self.reflector.verify_and_revise(
                state,
                parsed_output,
                citations=citations,
                session_state=session_state,
            )
        final_status, abstained = self._resolve_final_status(
            state,
            abstained=not parsed_output.sufficient_context,
        )
        session_summary, compacted = await self.synthesizer.persist_turn(
            tenant_id=state.tenant_id,
            session_id=state.session_id,
            query=state.query,
            answer_text=parsed_output.answer,
            parsed=parsed_output,
        )
        latency_ms = round((time.monotonic() - run_start) * 1000, 2)
        safe_log(
            _logger,
            logging.INFO,
            f"Completed agent run status={final_status}",
            event=ObservabilityEvent.AGENT_RUN_COMPLETE,
            request_id=state.request_id,
            tenant_id=state.tenant_id,
            session_id=state.session_id,
            status=final_status,
            step_count=state.step_count,
            tokens_used=state.tokens_used,
            cost_usd=round(state.cost_usd, 8),
            latency_ms=latency_ms,
        )
        return AgentRunResult(
            request_id=state.request_id,
            tenant_id=state.tenant_id,
            session_id=state.session_id,
            answer=parsed_output.answer,
            citations=citations,
            abstained=abstained,
            status=final_status,
            plan=state.plan,
            pending_action=state.pending_action,
            traces=state.traces,
            retrieved_results=list(state.retrieved_results),
            tool_outputs=list(state.tool_outputs),
            step_count=state.step_count,
            tokens_used=state.tokens_used,
            cost_usd=round(state.cost_usd, 8),
            latency_ms=latency_ms,
            degraded_to_sparse=state.degraded_to_sparse,
            user_pinned=parsed_output.pin_user_message,
            pin_reason=parsed_output.pin_reason,
            session_summary=session_summary,
            compacted=compacted,
            reflection=reflection_trace,
        )

    async def run(
        self,
        *,
        request_id: str,
        tenant_id: str,
        session_id: str = "default",
        query: str,
        top_k: int = 5,
        search_mode: Literal["dense", "sparse", "hybrid"] = "hybrid",
        include_superseded: bool = False,
    ) -> AgentRunResult:
        """Execute bounded `PLAN -> ACT -> REFINE -> GATE -> SYNTHESIZE` workflow."""
        run_start = time.monotonic()
        state = AgentState(
            request_id=request_id,
            tenant_id=tenant_id,
            session_id=session_id,
            query=query,
        )
        session_state: SessionState | None = (
            await self.memory_manager.get_context(tenant_id, session_id)
            if self.memory_manager is not None
            else None
        )
        available_tools = await self.mcp_client.list_tools()
        plan, plan_usage = await self.planner.create_plan(
            request_id=request_id,
            tenant_id=tenant_id,
            query=query,
            available_tools=available_tools,
            session_summary=session_state.summary if session_state is not None else "",
        )
        state.plan = plan
        state.tokens_used += plan_usage.total_tokens
        state.cost_usd += plan_usage.cost_usd
        state.traces.append(
            AgentStepTrace(
                step_number=0,
                state="PLAN",
                action="plan",
                detail=f"Planned {len(plan.steps)} steps for intent={plan.intent}.",
                tokens_used=plan_usage.total_tokens,
                success=True,
            )
        )

        if plan.intent == "needs_clarification" and not plan.steps:
            return await self._finish_ask_user(state, plan.reasoning, run_start)

        batches = self.step_executor.build_step_batches(plan.steps)
        read_batches = [b for b in batches if b[0].action in _READ_PHASE_ACTIONS]
        approval_batches = [b for b in batches if b[0].action == "request_approval"]

        early = await self._execute_planned_reads(
            state,
            read_batches,
            session_state=session_state,
            run_start=run_start,
            top_k=top_k,
            search_mode=search_mode,
            include_superseded=include_superseded,
        )
        if early is not None:
            return early

        skip_planned_approvals = False
        if self._should_refine(state, plan):
            early = await self._run_refine_phase(
                state,
                available_tools=available_tools,
                session_state=session_state,
                run_start=run_start,
                top_k=top_k,
                search_mode=search_mode,
                include_superseded=include_superseded,
            )
            if early is not None:
                return early
            refine_traces = [t for t in state.traces if t.state == "REFINE" and t.action == "done"]
            if refine_traces:
                rationale = (refine_traces[-1].detail or "").lower()
                if any(
                    marker in rationale
                    for marker in (
                        "ineligible",
                        "not eligible",
                        "decline",
                        "prohibit",
                        "already refunded",
                        "exceed",
                        "do not draft",
                        "cannot",
                        "disputed",
                        "blocked",
                    )
                ):
                    skip_planned_approvals = True

        if not skip_planned_approvals:
            early = await self._execute_planned_approvals(
                state,
                approval_batches,
                session_state=session_state,
                run_start=run_start,
                top_k=top_k,
                search_mode=search_mode,
                include_superseded=include_superseded,
            )
            if early is not None:
                return early

        return await self._synthesize_and_finalize(
            state,
            session_state=session_state,
            run_start=run_start,
        )


__all__ = ["AgentRuntime"]
