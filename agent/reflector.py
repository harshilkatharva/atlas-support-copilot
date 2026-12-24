"""Bounded self-reflection verifying grounded answers against retrieved evidence."""

from __future__ import annotations

import logging
import time
from typing import Any

from agent.guards import ExecutionBudgetGuard
from agent.models import AgentState, AgentStepTrace, ReflectionTrace, ReflectionVerdict
from agent.synthesizer import AnswerSynthesizer
from app.schemas import Citation
from core.config import get_settings
from gateway.exceptions import LLMError
from gateway.observability import ObservabilityEvent, get_logger, safe_log
from memory.models import SessionState
from prompts.manager import PromptTemplateManager
from rag.models import GroundedAnswerOutput
from rag.service import build_grounded_citations
from retrieval.models import RetrievalResult
from retrieval.sanitizer import format_untrusted_source_block

_logger = get_logger("atlas.agent.reflector")


class EvidenceReflector:
    """Runs bounded verification and revision rounds on synthesized answers."""

    def __init__(
        self,
        *,
        llm_service: Any,
        prompt_manager: PromptTemplateManager | None = None,
        max_revisions: int | None = None,
    ) -> None:
        self.llm_service = llm_service
        self.prompt_manager = prompt_manager or PromptTemplateManager()
        configured = (
            max_revisions if max_revisions is not None else get_settings().max_reflection_revisions
        )
        self.max_revisions = max(0, int(configured))

    async def verify_and_revise(
        self,
        state: AgentState,
        draft: GroundedAnswerOutput,
        *,
        citations: list[Citation],
        session_state: SessionState | None = None,
        budget_guard: ExecutionBudgetGuard | None = None,
        run_start: float | None = None,
    ) -> tuple[GroundedAnswerOutput, list[Citation], ReflectionTrace]:
        """Audit `draft` up to `max_revisions` times against isolated KB/tool evidence."""
        initial_answer = draft.answer
        current = draft.model_copy(deep=True)
        current_citations = list(citations)
        issues_found: list[str] = []
        revision_count = 0

        if self.max_revisions <= 0:
            trace = ReflectionTrace(
                revision_count=0,
                initial_answer=initial_answer,
                final_answer=current.answer,
                issues_found=[],
                revised=False,
            )
            return current, current_citations, trace

        retrieved_for_check: list[RetrievalResult] = (
            []
            if (state.plan is not None and state.plan.intent == "out_of_scope")
            else state.retrieved_results
        )
        context_blocks = "\n\n".join(
            format_untrusted_source_block(item) for item in retrieved_for_check
        )
        tool_outputs_text = AnswerSynthesizer.format_tool_outputs(state.tool_outputs)
        session_summary = session_state.summary if session_state is not None else ""

        for _ in range(self.max_revisions):
            if budget_guard is not None and run_start is not None:
                cap = budget_guard.check_cap(state, run_start, pending_steps=0)
                if cap in {"tokens", "wall_clock"}:
                    state.traces.append(
                        AgentStepTrace(
                            step_number=len(state.traces) + 1,
                            state="REFLECT",
                            action="reflect",
                            detail=f"Evidence reflection stopped on {cap} cap.",
                            tokens_used=0,
                            success=True,
                        )
                    )
                    break
            step_start = time.monotonic()
            sys_prompt, user_prompt = self.prompt_manager.render_agent_reflector_prompts(
                tenant_id=state.tenant_id,
                query=state.query,
                draft_answer=current.answer,
                context_blocks=context_blocks,
                tool_outputs_text=tool_outputs_text,
                session_summary=session_summary,
                approval_pending_note=AnswerSynthesizer.build_approval_pending_note(state),
            )
            messages: list[Any] = [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_prompt},
            ]
            # Use ChatMessage instances compatible with LLMProviderManager & test doubles.
            from gateway.llm.models import ChatMessage

            chat_messages = [
                ChatMessage(role="system", content=messages[0]["content"]),
                ChatMessage(role="user", content=messages[1]["content"]),
            ]
            try:
                llm_resp = await self.llm_service.complete(
                    chat_messages,
                    response_schema=ReflectionVerdict,
                )
            except LLMError as err:
                elapsed_ms = round((time.monotonic() - step_start) * 1000, 2)
                safe_log(
                    _logger,
                    logging.WARNING,
                    f"Evidence reflection skipped due to LLM error: {err}",
                    event=ObservabilityEvent.AGENT_REFLECTION,
                    request_id=state.request_id,
                    tenant_id=state.tenant_id,
                )
                state.traces.append(
                    AgentStepTrace(
                        step_number=len(state.traces) + 1,
                        state="REFLECT",
                        action="reflect",
                        detail=f"Evidence reflection skipped on LLM error: {err}",
                        tokens_used=0,
                        latency_ms=elapsed_ms,
                        success=False,
                    )
                )
                break
            state.record_llm_response(llm_resp)

            verdict = self._parse_verdict(llm_resp.parsed, llm_resp.content)
            elapsed_ms = round((time.monotonic() - step_start) * 1000, 2)

            if verdict.passed:
                state.traces.append(
                    AgentStepTrace(
                        step_number=len(state.traces) + 1,
                        state="REFLECT",
                        action="reflect",
                        detail="Evidence reflection passed.",
                        tokens_used=llm_resp.usage.total_tokens,
                        latency_ms=elapsed_ms,
                        success=True,
                    )
                )
                break

            revision_count += 1
            for issue in verdict.issues:
                if issue and issue not in issues_found:
                    issues_found.append(issue)

            if verdict.should_abstain:
                current.sufficient_context = False
                if verdict.revised_answer and verdict.revised_answer.strip():
                    current.answer = verdict.revised_answer.strip()
                current.cited_chunk_ids = list(verdict.cited_chunk_ids)
                current_citations = build_grounded_citations(
                    current.answer,
                    retrieved_for_check,
                    current.cited_chunk_ids,
                    allow_fallback=False,
                )
            else:
                if verdict.revised_answer and verdict.revised_answer.strip():
                    current.answer = verdict.revised_answer.strip()
                if verdict.cited_chunk_ids:
                    current.cited_chunk_ids = list(verdict.cited_chunk_ids)
                current_citations = build_grounded_citations(
                    current.answer,
                    retrieved_for_check,
                    current.cited_chunk_ids,
                    allow_fallback=current.sufficient_context,
                )

            state.traces.append(
                AgentStepTrace(
                    step_number=len(state.traces) + 1,
                    state="REFLECT",
                    action="reflect",
                    detail=(
                        f"Evidence reflection revised draft (round={revision_count}, "
                        f"issues={len(verdict.issues)}, should_abstain={verdict.should_abstain})."
                    ),
                    tokens_used=llm_resp.usage.total_tokens,
                    latency_ms=elapsed_ms,
                    success=True,
                )
            )
            if verdict.should_abstain or revision_count >= self.max_revisions:
                break

        revised = revision_count > 0 or current.answer != initial_answer
        trace = ReflectionTrace(
            revision_count=revision_count,
            initial_answer=initial_answer,
            final_answer=current.answer,
            issues_found=issues_found,
            revised=revised,
        )
        safe_log(
            _logger,
            logging.INFO,
            "Completed bounded evidence reflection",
            event=ObservabilityEvent.AGENT_REFLECTION,
            request_id=state.request_id,
            tenant_id=state.tenant_id,
            revision_count=trace.revision_count,
            revised=trace.revised,
            issue_count=len(trace.issues_found),
        )
        return current, current_citations, trace

    @staticmethod
    def _parse_verdict(parsed: Any, raw_content: str) -> ReflectionVerdict:
        if isinstance(parsed, ReflectionVerdict):
            return parsed
        if raw_content:
            return ReflectionVerdict.model_validate_json(raw_content)
        return ReflectionVerdict(passed=True)


__all__ = ["EvidenceReflector"]
