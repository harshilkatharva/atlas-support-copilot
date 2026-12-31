"""Observation-driven step refinement loop (`NextStepDecision`) for multi-step workflows."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel

from agent.executor import StepExecutor
from agent.guards import ExecutionBudgetGuard
from agent.models import (
    AgentState,
    AgentStepTrace,
    NextStepDecision,
    build_chat_messages_with_history,
    has_user_refund_intent,
)
from agent.synthesizer import AnswerSynthesizer
from mcp_server.client import MCPToolSpec
from mcp_server.schemas import STATE_CHANGING_TOOLS
from memory.models import SessionState
from prompts.manager import PromptTemplateManager
from retrieval.sanitizer import format_untrusted_source_block


class RefineOutcome(BaseModel):
    """Result returned by `ObservationRefiner.refine` controlling outer runtime transitions."""

    status: Literal["continue", "ask_user", "cap_exceeded", "awaiting_approval"]
    cap_reason: Literal["steps", "tokens", "wall_clock"] | None = None
    question: str = ""
    skip_remaining_approvals: bool = False


class ObservationRefiner:
    """Runs bounded post-observation decisions over retrieved KB chunks and MCP tool outputs."""

    def __init__(
        self,
        *,
        llm_service: Any,
        step_executor: StepExecutor,
        budget_guard: ExecutionBudgetGuard,
        prompt_manager: PromptTemplateManager | None = None,
    ) -> None:
        self.llm_service = llm_service
        self.step_executor = step_executor
        self.budget_guard = budget_guard
        self.prompt_manager = prompt_manager or PromptTemplateManager()

    def _cap_outcome(
        self,
        state: AgentState,
        reason: Literal["steps", "tokens", "wall_clock"],
        run_start: float,
    ) -> RefineOutcome:
        self.budget_guard.record_cap_exceeded(state, reason, run_start)
        return RefineOutcome(status="cap_exceeded", cap_reason=reason)

    async def refine(
        self,
        state: AgentState,
        *,
        available_tools: list[MCPToolSpec],
        session_state: SessionState | None,
        run_start: float,
        top_k: int = 5,
        search_mode: Literal["dense", "sparse", "hybrid"] = "hybrid",
        include_superseded: bool = False,
    ) -> RefineOutcome:
        """Iteratively inspect evidence and run follow-up KB/tool steps within configured caps."""
        session_summary = session_state.summary if session_state is not None else ""
        while True:
            pre_cap = self.budget_guard.check_cap(state, run_start, pending_steps=0)
            if pre_cap in {"tokens", "wall_clock"}:
                return self._cap_outcome(state, pre_cap, run_start)

            context_blocks = "\n\n".join(
                format_untrusted_source_block(item) for item in state.retrieved_results
            )
            tool_outputs_text = AnswerSynthesizer.format_tool_outputs(state.tool_outputs)
            sys_prompt, user_prompt = self.prompt_manager.render_agent_refiner_prompts(
                tenant_id=state.tenant_id,
                query=state.query,
                context_blocks=context_blocks,
                tool_outputs_text=tool_outputs_text,
                available_tools=available_tools,
                session_summary=session_summary,
            )
            llm_resp = await self.llm_service.complete(
                build_chat_messages_with_history(
                    sys_prompt,
                    user_prompt,
                    session_state.messages if session_state is not None else None,
                ),
                response_schema=NextStepDecision,
            )
            state.record_llm_response(llm_resp)

            if isinstance(llm_resp.parsed, NextStepDecision):
                decision = llm_resp.parsed
            else:
                decision = NextStepDecision.model_validate_json(llm_resp.content)

            state.traces.append(
                AgentStepTrace(
                    step_number=state.step_count,
                    state="REFINE",
                    action=decision.action,
                    detail=decision.rationale,
                    tool_name=decision.tool_name,
                    tool_args=dict(decision.tool_args) if decision.tool_args else None,
                    tokens_used=llm_resp.usage.total_tokens,
                    success=True,
                )
            )

            post_llm_cap = self.budget_guard.check_cap(state, run_start, pending_steps=0)
            if post_llm_cap in {"tokens", "wall_clock"}:
                return self._cap_outcome(state, post_llm_cap, run_start)

            if decision.action == "done":
                return RefineOutcome(
                    status="continue",
                    skip_remaining_approvals=decision.skip_remaining_approvals,
                )

            if decision.action == "ask_user":
                question = (decision.question or decision.rationale).strip()
                return RefineOutcome(status="ask_user", question=question)

            if decision.action == "retrieve_kb":
                kb_query = (decision.kb_query or state.query).strip()
                if kb_query.lower() in state.seen_kb_queries:
                    return RefineOutcome(
                        status="continue",
                        skip_remaining_approvals=decision.skip_remaining_approvals,
                    )
                step_cap = self.budget_guard.check_cap(state, run_start, pending_steps=1)
                if step_cap is not None:
                    return self._cap_outcome(state, step_cap, run_start)
                await self.step_executor.execute_retrieve_kb(
                    state,
                    kb_query,
                    top_k=top_k,
                    search_mode=search_mode,
                    include_superseded=include_superseded,
                )
                continue

            if decision.action in {"call_mcp_tool", "request_approval"}:
                is_refund_gate = (
                    decision.action == "request_approval"
                    or (decision.tool_name or "").strip() in STATE_CHANGING_TOOLS
                )
                if is_refund_gate and not has_user_refund_intent(state, session_state):
                    state.traces.append(
                        AgentStepTrace(
                            step_number=state.step_count,
                            state="REFINE",
                            action="done",
                            detail=(
                                "Skipped unsolicited refund escalation: live request only asked "
                                "for status/lookup without a customer refund request."
                            ),
                            tokens_used=0,
                            success=True,
                        )
                    )
                    return RefineOutcome(status="continue", skip_remaining_approvals=True)
                step_cap = self.budget_guard.check_cap(state, run_start, pending_steps=1)
                if step_cap is not None:
                    return self._cap_outcome(state, step_cap, run_start)
                linked_order = await self.step_executor.execute_tool_call(
                    state,
                    decision.action,
                    decision.tool_name or "",
                    decision.tool_args,
                )
                if state.status == "awaiting_approval":
                    return RefineOutcome(status="awaiting_approval")
                if linked_order is not None and linked_order not in state.fetched_order_ids:
                    hyd_cap = self.budget_guard.check_cap(state, run_start, pending_steps=1)
                    if hyd_cap is not None:
                        return self._cap_outcome(state, hyd_cap, run_start)
                    await self.step_executor.auto_hydrate_order(state, linked_order)
                continue

            return RefineOutcome(status="continue")


__all__ = ["ObservationRefiner", "RefineOutcome"]
