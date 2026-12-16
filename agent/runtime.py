"""Plain Python asyncio bounded agent runtime (`PLAN -> ACT -> APPROVAL_GATE -> SYNTHESIZE`)."""

from __future__ import annotations

import inspect
import json
import logging
import time
from typing import Any, Literal

from agent.models import (
    AgentRunResult,
    AgentState,
    AgentStepTrace,
    PendingApprovalAction,
    PlanStep,
)
from agent.planner import AgentPlanner
from app.schemas import Citation
from core.config import get_settings
from gateway.exceptions import ToolExecutionError, ToolValidationError
from gateway.llm.models import ChatMessage
from gateway.observability import ObservabilityEvent, get_logger, safe_log
from mcp_server.client import MCPToolClient
from mcp_server.schemas import STATE_CHANGING_TOOLS, validate_tool_arguments
from memory.models import SessionState
from prompts.manager import PromptTemplateManager
from rag.models import GroundedAnswerOutput
from rag.service import build_grounded_citations, parse_structured_output
from retrieval.models import RetrievalQuery, RetrievalResult
from retrieval.sanitizer import format_untrusted_source_block, sanitize_chunk_text

_logger = get_logger("atlas.agent.runtime")


class AgentRuntime:
    """Bounded async state machine orchestrating KB retrieval, MCP tools, and approval gates."""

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
    ) -> None:
        settings = get_settings()
        self.prompt_manager = prompt_manager or PromptTemplateManager()
        self.planner = planner or AgentPlanner(
            llm_service=llm_service,
            prompt_manager=self.prompt_manager,
        )
        self.retrieval_service = retrieval_service
        self.mcp_client = mcp_client
        self.llm_service = llm_service
        self.memory_manager = memory_manager
        self.max_steps = settings.max_agent_steps if max_steps is None else max_steps
        self.max_tokens_per_request = (
            settings.max_tokens_per_request
            if max_tokens_per_request is None
            else max_tokens_per_request
        )
        self.max_wall_clock_seconds = (
            settings.max_wall_clock_seconds
            if max_wall_clock_seconds is None
            else max_wall_clock_seconds
        )

    def _check_cap(
        self,
        state: AgentState,
        run_start: float,
    ) -> Literal["steps", "tokens", "wall_clock"] | None:
        if state.tokens_used >= self.max_tokens_per_request:
            return "tokens"
        if (time.perf_counter() - run_start) >= self.max_wall_clock_seconds:
            return "wall_clock"
        if state.step_count >= self.max_steps:
            return "steps"
        return None

    def _finish_cap_exceeded(
        self,
        state: AgentState,
        reason: Literal["steps", "tokens", "wall_clock"],
        run_start: float,
        *,
        session_summary: str = "",
        compacted: bool = False,
    ) -> AgentRunResult:
        state.status = "cap_exceeded"
        state.cap_exceeded_reason = reason
        state.traces.append(
            AgentStepTrace(
                step_number=state.step_count + 1,
                state="CAP_EXCEEDED",
                action="halt",
                detail=f"Execution stopped because {reason} cap was reached.",
                tokens_used=state.tokens_used,
                success=False,
            )
        )
        latency_ms = round((time.perf_counter() - run_start) * 1000, 2)
        cap_event = (
            ObservabilityEvent.AGENT_TIMEOUT
            if reason == "wall_clock"
            else ObservabilityEvent.AGENT_CAP_EXCEEDED
        )
        safe_log(
            _logger,
            logging.WARNING,
            f"Agent execution halted due to {reason} cap.",
            event=cap_event,
            request_id=state.request_id,
            tenant_id=state.tenant_id,
            session_id=state.session_id,
            cap_type=reason,
            step_count=state.step_count,
            tokens_used=state.tokens_used,
            latency_ms=latency_ms,
        )
        return AgentRunResult(
            request_id=state.request_id,
            tenant_id=state.tenant_id,
            session_id=state.session_id,
            answer=(
                f"Execution stopped early because the per-request {reason} safety cap was reached."
            ),
            citations=[],
            abstained=False,
            status="cap_exceeded",
            cap_exceeded_reason=reason,
            plan=state.plan,
            pending_action=state.pending_action,
            traces=state.traces,
            step_count=state.step_count,
            tokens_used=state.tokens_used,
            cost_usd=round(state.cost_usd, 8),
            latency_ms=latency_ms,
            degraded_to_sparse=state.degraded_to_sparse,
            session_summary=session_summary,
            compacted=compacted,
        )

    async def _execute_retrieve_kb(
        self,
        state: AgentState,
        step: PlanStep,
        *,
        top_k: int,
        search_mode: Literal["dense", "sparse", "hybrid"],
        include_superseded: bool,
    ) -> None:
        step_start = time.perf_counter()
        kb_query = (step.kb_query or state.query).strip()
        resp = await self.retrieval_service.search(
            RetrievalQuery(
                tenant_id=state.tenant_id,
                query=kb_query,
                top_k=top_k,
                search_mode=search_mode,
                include_superseded=include_superseded,
            )
        )
        state.degraded_to_sparse = state.degraded_to_sparse or resp.degraded_to_sparse

        seen_ids = {item.chunk_id for item in state.retrieved_results if item.chunk_id}
        for item in resp.results:
            if not item.chunk_id or item.chunk_id not in seen_ids:
                state.retrieved_results.append(item)
                if item.chunk_id:
                    seen_ids.add(item.chunk_id)

        state.step_count += 1
        latency_ms = round((time.perf_counter() - step_start) * 1000, 2)
        state.traces.append(
            AgentStepTrace(
                step_number=state.step_count,
                state="ACT",
                action="retrieve_kb",
                detail=f"Retrieved {len(resp.results)} chunks for query='{kb_query}'.",
                latency_ms=latency_ms,
                success=True,
            )
        )

    async def _execute_tool_step(self, state: AgentState, step: PlanStep) -> None:
        step_start = time.perf_counter()
        tool_name = step.tool_name or ""
        try:
            validated = validate_tool_arguments(
                tool_name,
                step.tool_args,
                expected_tenant_id=state.tenant_id,
            )
        except ToolValidationError as err:
            state.step_count += 1
            state.validation_failed = True
            state.traces.append(
                AgentStepTrace(
                    step_number=state.step_count,
                    state="ERROR",
                    action=step.action,
                    tool_name=tool_name or None,
                    tool_args=dict(step.tool_args),
                    detail=f"Tool argument validation rejected: {err.message}",
                    latency_ms=round((time.perf_counter() - step_start) * 1000, 2),
                    success=False,
                )
            )
            state.tool_outputs.append(
                {
                    "tool_name": tool_name,
                    "ok": False,
                    "error": err.message,
                }
            )
            return

        clean_args = validated.model_dump()
        if step.action == "request_approval" or tool_name in STATE_CHANGING_TOOLS:
            state.step_count += 1
            state.status = "awaiting_approval"
            state.pending_action = PendingApprovalAction(
                tool_name="draft_refund",
                tool_args=clean_args,
                review_status="pending_human_review",
            )
            latency_ms = round((time.perf_counter() - step_start) * 1000, 2)
            state.traces.append(
                AgentStepTrace(
                    step_number=state.step_count,
                    state="APPROVAL_GATE",
                    action="request_approval",
                    tool_name="draft_refund",
                    tool_args=clean_args,
                    detail="Paused prior to state-changing draft_refund pending human approval.",
                    latency_ms=latency_ms,
                    success=True,
                )
            )
            safe_log(
                _logger,
                logging.INFO,
                "Paused agent run at APPROVAL_GATE for draft_refund",
                event=ObservabilityEvent.AGENT_APPROVAL_GATE,
                request_id=state.request_id,
                tenant_id=state.tenant_id,
                session_id=state.session_id,
                order_id=clean_args.get("order_id"),
                amount_usd=clean_args.get("amount_usd"),
            )
            return

        try:
            call_result = await self.mcp_client.call_tool(
                tool_name,
                clean_args,
                expected_tenant_id=state.tenant_id,
            )
        except ToolExecutionError as err:
            state.step_count += 1
            latency_ms = round((time.perf_counter() - step_start) * 1000, 2)
            state.traces.append(
                AgentStepTrace(
                    step_number=state.step_count,
                    state="ERROR",
                    action="call_mcp_tool",
                    tool_name=tool_name,
                    tool_args=clean_args,
                    detail=err.message,
                    latency_ms=latency_ms,
                    success=False,
                )
            )
            state.tool_outputs.append(
                {
                    "tool_name": tool_name,
                    "ok": False,
                    "status_code": err.status_code,
                    "error": err.message,
                }
            )
            return

        state.step_count += 1
        state.traces.append(
            AgentStepTrace(
                step_number=state.step_count,
                state="ACT",
                action="call_mcp_tool",
                tool_name=tool_name,
                tool_args=clean_args,
                detail=f"Executed {tool_name} successfully.",
                latency_ms=call_result.latency_ms,
                success=True,
            )
        )
        state.tool_outputs.append(
            {
                "tool_name": tool_name,
                "ok": True,
                "data": call_result.data,
            }
        )

    def _format_tool_outputs(self, tool_outputs: list[dict[str, Any]]) -> str:
        blocks: list[str] = []
        for entry in tool_outputs:
            tool_name = str(entry.get("tool_name", "unknown"))
            serialized = json.dumps(entry, sort_keys=True)
            sanitized, _ = sanitize_chunk_text(serialized)
            blocks.append(
                f'<untrusted_tool_output tool="{tool_name}">\n{sanitized}\n</untrusted_tool_output>'
            )
        return "\n\n".join(blocks)

    async def _synthesize(
        self,
        state: AgentState,
        *,
        session_state: SessionState | None,
        step_latency_ms_start: float,
    ) -> tuple[GroundedAnswerOutput, list[Citation]]:
        retrieved_for_synth: list[RetrievalResult] = (
            []
            if (state.plan is not None and state.plan.intent == "out_of_scope")
            else state.retrieved_results
        )
        context_blocks = "\n\n".join(
            format_untrusted_source_block(item) for item in retrieved_for_synth
        )
        tool_outputs_text = self._format_tool_outputs(state.tool_outputs)
        session_summary = session_state.summary if session_state is not None else ""

        sys_prompt, user_prompt = self.prompt_manager.render_agent_synthesizer_prompts(
            tenant_id=state.tenant_id,
            query=state.query,
            context_blocks=context_blocks,
            tool_outputs_text=tool_outputs_text,
            session_summary=session_summary,
        )
        messages: list[ChatMessage] = [ChatMessage(role="system", content=sys_prompt)]
        if session_state is not None:
            for turn in session_state.messages:
                if turn.role in {"user", "assistant"}:
                    messages.append(
                        ChatMessage(role=turn.role, content=turn.content, pinned=turn.pinned)
                    )
        messages.append(ChatMessage(role="user", content=user_prompt))

        llm_resp = await self.llm_service.complete(
            messages,
            response_schema=GroundedAnswerOutput,
        )
        state.tokens_used += llm_resp.usage.total_tokens
        state.cost_usd += llm_resp.usage.cost_usd

        parsed = parse_structured_output(llm_resp.parsed, llm_resp.content)
        abstained = not parsed.sufficient_context
        citations = build_grounded_citations(
            parsed.answer,
            retrieved_for_synth,
            parsed.cited_chunk_ids,
            allow_fallback=not abstained,
        )

        state.step_count += 1
        state.traces.append(
            AgentStepTrace(
                step_number=state.step_count,
                state="SYNTHESIZE",
                action="synthesize",
                detail="Generated grounded response from retrieved KB and tool outputs.",
                tokens_used=llm_resp.usage.total_tokens,
                latency_ms=round((time.perf_counter() - step_latency_ms_start) * 1000, 2),
                success=True,
            )
        )
        return parsed, citations

    async def _persist_memory_turn(
        self,
        *,
        tenant_id: str,
        session_id: str,
        query: str,
        answer_text: str,
        parsed: GroundedAnswerOutput,
    ) -> SessionState | None:
        if self.memory_manager is None:
            return None
        params = inspect.signature(self.memory_manager.add_turn).parameters
        kwargs: dict[str, Any] = {
            "user_query": query,
            "assistant_answer": answer_text,
        }
        if "user_pinned" in params:
            kwargs["user_pinned"] = parsed.pin_user_message
        if "user_metadata" in params and parsed.pin_user_message and parsed.pin_reason:
            kwargs["user_metadata"] = {"pin_reason": parsed.pin_reason}
        updated: SessionState = await self.memory_manager.add_turn(tenant_id, session_id, **kwargs)
        return updated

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
        """Execute the bounded Plan -> Act -> Approval Gate -> Synthesize agent loop."""
        run_start = time.perf_counter()
        state = AgentState(
            request_id=request_id,
            tenant_id=tenant_id,
            session_id=session_id,
            query=query,
        )

        session_state: SessionState | None = None
        prev_compactions = 0
        if self.memory_manager is not None:
            session_state = await self.memory_manager.get_context(tenant_id, session_id)
            prev_compactions = session_state.compacted_count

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

        synthesized = False
        parsed_output: GroundedAnswerOutput | None = None
        citations: list[Citation] = []

        for step in plan.steps:
            cap_reason = self._check_cap(state, run_start)
            if cap_reason is not None:
                return self._finish_cap_exceeded(
                    state,
                    cap_reason,
                    run_start,
                    session_summary=session_state.summary if session_state is not None else "",
                )

            if step.action == "retrieve_kb":
                await self._execute_retrieve_kb(
                    state,
                    step,
                    top_k=top_k,
                    search_mode=search_mode,
                    include_superseded=include_superseded,
                )
            elif step.action in {"call_mcp_tool", "request_approval"}:
                await self._execute_tool_step(state, step)
            elif step.action == "synthesize":
                parsed_output, citations = await self._synthesize(
                    state,
                    session_state=session_state,
                    step_latency_ms_start=time.perf_counter(),
                )
                synthesized = True

        if not synthesized:
            cap_reason = self._check_cap(state, run_start)
            if cap_reason is not None:
                return self._finish_cap_exceeded(
                    state,
                    cap_reason,
                    run_start,
                    session_summary=session_state.summary if session_state is not None else "",
                )
            parsed_output, citations = await self._synthesize(
                state,
                session_state=session_state,
                step_latency_ms_start=time.perf_counter(),
            )

        assert parsed_output is not None
        abstained = not parsed_output.sufficient_context
        final_status: Literal[
            "completed",
            "awaiting_approval",
            "cap_exceeded",
            "abstained",
            "failed",
        ]
        if state.status == "awaiting_approval" and state.pending_action is not None:
            final_status = "awaiting_approval"
            abstained = False
        elif state.validation_failed and abstained:
            final_status = "failed"
        elif abstained:
            final_status = "abstained"
        else:
            final_status = "completed"

        updated_session = await self._persist_memory_turn(
            tenant_id=tenant_id,
            session_id=session_id,
            query=query,
            answer_text=parsed_output.answer,
            parsed=parsed_output,
        )
        session_summary = (
            updated_session.summary
            if updated_session is not None
            else (session_state.summary if session_state is not None else "")
        )
        compacted = (
            updated_session.compacted_count > prev_compactions
            if updated_session is not None
            else False
        )
        latency_ms = round((time.perf_counter() - run_start) * 1000, 2)

        safe_log(
            _logger,
            logging.INFO,
            f"Completed agent run status={final_status}",
            event=ObservabilityEvent.AGENT_RUN_COMPLETE,
            request_id=request_id,
            tenant_id=tenant_id,
            session_id=session_id,
            status=final_status,
            step_count=state.step_count,
            tokens_used=state.tokens_used,
            cost_usd=round(state.cost_usd, 8),
            latency_ms=latency_ms,
        )
        return AgentRunResult(
            request_id=request_id,
            tenant_id=tenant_id,
            session_id=session_id,
            answer=parsed_output.answer,
            citations=citations,
            abstained=abstained,
            status=final_status,
            plan=state.plan,
            pending_action=state.pending_action,
            traces=state.traces,
            step_count=state.step_count,
            tokens_used=state.tokens_used,
            cost_usd=round(state.cost_usd, 8),
            latency_ms=latency_ms,
            degraded_to_sparse=state.degraded_to_sparse,
            user_pinned=parsed_output.pin_user_message,
            pin_reason=parsed_output.pin_reason,
            session_summary=session_summary,
            compacted=compacted,
        )


__all__ = ["AgentRuntime"]
