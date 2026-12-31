"""Thin async state-machine orchestrator composing planner, guards, executor, refiner, and synthesizer."""

from __future__ import annotations

import inspect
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
    has_user_refund_intent,
)
from agent.planner import AgentPlanner
from agent.refiner import ObservationRefiner
from agent.reflector import EvidenceReflector
from agent.synthesizer import AnswerSynthesizer
from app.schemas import Citation
from gateway.observability import ObservabilityEvent, get_logger, safe_log
from guardrails import GuardrailService
from mcp_server.client import MCPToolClient
from memory.models import SessionState
from prompts.manager import PromptTemplateManager
from rag.service import supports_kwarg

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
        guardrail_service: Any | None = None,
    ) -> None:
        self.prompt_manager = prompt_manager or PromptTemplateManager()
        self.retrieval_service = retrieval_service
        self.mcp_client = mcp_client
        self.llm_service = llm_service
        self.memory_manager = memory_manager
        self.guardrail_service = guardrail_service or GuardrailService()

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

    @staticmethod
    def _build_run_result(
        state: AgentState,
        *,
        answer: str,
        citations: list[Citation],
        abstained: bool,
        status: Literal[
            "completed",
            "awaiting_approval",
            "awaiting_user_input",
            "cap_exceeded",
            "abstained",
            "failed",
        ],
        run_start: float,
        cap_exceeded_reason: Literal["steps", "tokens", "wall_clock"] | None = None,
        guardrail_triggered: bool = False,
        user_pinned: bool = False,
        pin_reason: str = "",
        session_summary: str = "",
        compacted: bool = False,
        reflection: ReflectionTrace | None = None,
    ) -> AgentRunResult:
        return AgentRunResult(
            request_id=state.request_id,
            tenant_id=state.tenant_id,
            session_id=state.session_id,
            answer=answer,
            citations=citations,
            abstained=abstained,
            status=status,
            cap_exceeded_reason=cap_exceeded_reason,
            plan=state.plan,
            pending_action=state.pending_action,
            traces=state.traces,
            retrieved_results=list(state.retrieved_results),
            tool_outputs=list(state.tool_outputs),
            step_count=state.step_count,
            tokens_used=state.tokens_used,
            prompt_tokens=state.prompt_tokens,
            completion_tokens=state.completion_tokens,
            cost_usd=round(state.cost_usd, 8),
            model=state.model,
            provider=state.provider,
            fallback_used=state.fallback_used,
            latency_ms=round((time.monotonic() - run_start) * 1000, 2),
            degraded_to_sparse=state.degraded_to_sparse,
            guardrail_triggered=guardrail_triggered,
            user_pinned=user_pinned,
            pin_reason=pin_reason,
            session_summary=session_summary,
            compacted=compacted,
            reflection=reflection,
        )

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
        guardrail_triggered = False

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
            safe_query, answer, guardrail_triggered = self._redact_turn_text(
                state.query, parsed_output.answer
            )
            abstained = not parsed_output.sufficient_context
            user_pinned = parsed_output.pin_user_message
            pin_reason = parsed_output.pin_reason
            persist_kwargs: dict[str, Any] = {
                "tenant_id": state.tenant_id,
                "session_id": state.session_id,
                "query": safe_query,
                "answer_text": answer,
                "parsed": parsed_output,
            }
            if supports_kwarg(self.synthesizer.persist_turn, "citations"):
                persist_kwargs["citations"] = citations
            session_summary, compacted = await self.synthesizer.persist_turn(**persist_kwargs)

        return self._build_run_result(
            state,
            answer=answer,
            citations=citations,
            abstained=abstained,
            status="cap_exceeded",
            cap_exceeded_reason=reason,
            run_start=run_start,
            guardrail_triggered=guardrail_triggered,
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
        safe_query, clean_question, guardrail_triggered = self._redact_turn_text(
            state.query, clean_question
        )
        session_summary, compacted = await self.synthesizer.persist_turn(
            tenant_id=state.tenant_id,
            session_id=state.session_id,
            query=safe_query,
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
        return self._build_run_result(
            state,
            answer=clean_question,
            citations=[],
            abstained=False,
            status="awaiting_user_input",
            run_start=run_start,
            guardrail_triggered=guardrail_triggered,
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
    ) -> tuple[AgentRunResult | None, bool]:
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
            return await self._finish_ask_user(state, outcome.question, run_start), True
        if outcome.status == "cap_exceeded":
            return (
                await self._finish_cap_exceeded(
                    state,
                    outcome.cap_reason or "steps",
                    run_start,
                    session_state=session_state,
                    record=False,
                ),
                True,
            )
        return None, outcome.skip_remaining_approvals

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

    def _redact_turn_text(self, query: str, answer_text: str) -> tuple[str, str, bool]:
        if self.guardrail_service is None:
            return query, answer_text, False
        safe_query = self.guardrail_service.inspect_output(query).redacted_text if query else query
        checked_ans = self.guardrail_service.inspect_output(answer_text)
        return safe_query, checked_ans.redacted_text, bool(checked_ans.redacted)

    async def _synthesize_and_finalize(
        self,
        state: AgentState,
        *,
        session_state: SessionState | None,
        run_start: float,
    ) -> AgentRunResult:
        awaiting_approval = state.status == "awaiting_approval"
        cap_reason = self.budget_guard.check_cap(
            state,
            run_start,
            pending_steps=0 if awaiting_approval else 1,
        )
        if cap_reason is not None and not (awaiting_approval and cap_reason == "steps"):
            return await self._finish_cap_exceeded(
                state,
                cap_reason,
                run_start,
                session_state=session_state,
            )

        count_synth_step = not (
            awaiting_approval and state.step_count >= self.budget_guard.max_steps
        )
        parsed_output, citations = await self.synthesizer.synthesize(
            state,
            session_state=session_state,
            count_step=count_synth_step,
        )
        reflection_trace: ReflectionTrace | None = None
        if self.reflector is not None:
            reflect_params = inspect.signature(self.reflector.verify_and_revise).parameters
            reflect_kwargs: dict[str, Any] = {
                "citations": citations,
                "session_state": session_state,
            }
            if "budget_guard" in reflect_params:
                reflect_kwargs["budget_guard"] = self.budget_guard
            if "run_start" in reflect_params:
                reflect_kwargs["run_start"] = run_start
            parsed_output, citations, reflection_trace = await self.reflector.verify_and_revise(
                state,
                parsed_output,
                **reflect_kwargs,
            )
        final_status, abstained = self._resolve_final_status(
            state,
            abstained=not parsed_output.sufficient_context,
        )
        safe_query, safe_answer, guardrail_triggered = self._redact_turn_text(
            state.query, parsed_output.answer
        )
        parsed_output = parsed_output.model_copy(update={"answer": safe_answer})
        persist_kwargs: dict[str, Any] = {
            "tenant_id": state.tenant_id,
            "session_id": state.session_id,
            "query": safe_query,
            "answer_text": safe_answer,
            "parsed": parsed_output,
        }
        if supports_kwarg(self.synthesizer.persist_turn, "citations"):
            persist_kwargs["citations"] = citations
        if supports_kwarg(self.synthesizer.persist_turn, "state"):
            persist_kwargs["state"] = state
        session_summary, compacted = await self.synthesizer.persist_turn(**persist_kwargs)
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
        return self._build_run_result(
            state,
            answer=safe_answer,
            citations=citations,
            abstained=abstained,
            status=final_status,
            run_start=run_start,
            guardrail_triggered=guardrail_triggered,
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
        planner_params = inspect.signature(self.planner.create_plan).parameters
        planner_kwargs: dict[str, Any] = {
            "request_id": request_id,
            "tenant_id": tenant_id,
            "query": query,
            "available_tools": available_tools,
            "session_summary": session_state.summary if session_state is not None else "",
        }
        if "session_messages" in planner_params or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in planner_params.values()
        ):
            planner_kwargs["session_messages"] = (
                session_state.messages if session_state is not None else []
            )
        plan, plan_usage = await self.planner.create_plan(**planner_kwargs)
        state.plan = plan
        planner_resp = getattr(self.planner, "last_llm_response", None)
        if planner_resp is not None:
            state.record_llm_response(planner_resp)
        else:
            state.prompt_tokens += int(getattr(plan_usage, "prompt_tokens", 0) or 0)
            state.completion_tokens += int(getattr(plan_usage, "completion_tokens", 0) or 0)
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

        post_plan_cap = self.budget_guard.check_cap(state, run_start, pending_steps=0)
        if post_plan_cap in {"tokens", "wall_clock"}:
            return await self._finish_cap_exceeded(
                state,
                post_plan_cap,
                run_start,
                session_state=session_state,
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
            early, skip_planned_approvals = await self._run_refine_phase(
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

        if not skip_planned_approvals and has_user_refund_intent(state, session_state):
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
