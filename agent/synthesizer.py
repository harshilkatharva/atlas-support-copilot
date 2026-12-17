"""Grounded answer synthesis, untrusted tool formatting, citations, and turn persistence."""

from __future__ import annotations

import inspect
import json
import re
import time
from typing import Any

from agent.models import AgentState, AgentStepTrace
from app.schemas import Citation
from gateway.llm.models import ChatMessage
from memory.models import SessionState
from prompts.manager import PromptTemplateManager
from rag.models import GroundedAnswerOutput
from rag.service import build_grounded_citations, parse_structured_output
from retrieval.models import RetrievalResult
from retrieval.sanitizer import format_untrusted_source_block, sanitize_chunk_text

_TOOL_TAG_RE = re.compile(r"</?untrusted_tool_output[^>]*>", re.IGNORECASE)


class AnswerSynthesizer:
    """Synthesizes grounded customer answers from isolated KB and tool outputs."""

    def __init__(
        self,
        *,
        llm_service: Any,
        memory_manager: Any = None,
        prompt_manager: PromptTemplateManager | None = None,
    ) -> None:
        self.llm_service = llm_service
        self.memory_manager = memory_manager
        self.prompt_manager = prompt_manager or PromptTemplateManager()

    @staticmethod
    def format_tool_outputs(tool_outputs: list[dict[str, Any]]) -> str:
        """Sanitize tool payloads and wrap each entry in isolated `<untrusted_tool_output>` tags."""
        blocks: list[str] = []
        for entry in tool_outputs:
            tool_name = str(entry.get("tool_name") or entry.get("tool") or "unknown")
            serialized = json.dumps(entry, sort_keys=True)
            sanitized, _ = sanitize_chunk_text(serialized)
            sanitized = _TOOL_TAG_RE.sub("[REDACTED_TAG]", sanitized)
            blocks.append(
                f'<untrusted_tool_output tool="{tool_name}">\n{sanitized}\n</untrusted_tool_output>'
            )
        return "\n\n".join(blocks)

    async def synthesize(
        self,
        state: AgentState,
        *,
        session_state: SessionState | None = None,
        cap_reached_note: str = "",
        count_step: bool = True,
    ) -> tuple[GroundedAnswerOutput, list[Citation]]:
        """Generate `GroundedAnswerOutput`, resolve citations, and append a `SYNTHESIZE` trace."""
        step_start = time.monotonic()
        retrieved_for_synth: list[RetrievalResult] = (
            []
            if (state.plan is not None and state.plan.intent == "out_of_scope")
            else state.retrieved_results
        )
        context_blocks = "\n\n".join(
            format_untrusted_source_block(item) for item in retrieved_for_synth
        )
        tool_outputs_text = self.format_tool_outputs(state.tool_outputs)
        session_summary = session_state.summary if session_state is not None else ""

        sys_prompt, user_prompt = self.prompt_manager.render_agent_synthesizer_prompts(
            tenant_id=state.tenant_id,
            query=state.query,
            context_blocks=context_blocks,
            tool_outputs_text=tool_outputs_text,
            session_summary=session_summary,
            cap_reached_note=cap_reached_note,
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

        if count_step:
            state.step_count += 1
        trace_step = state.step_count if count_step else state.step_count + 1
        state.traces.append(
            AgentStepTrace(
                step_number=trace_step,
                state="SYNTHESIZE",
                action="synthesize",
                detail="Generated grounded response from retrieved KB and tool outputs.",
                tokens_used=llm_resp.usage.total_tokens,
                latency_ms=round((time.monotonic() - step_start) * 1000, 2),
                success=True,
            )
        )
        return parsed, citations

    async def persist_turn(
        self,
        *,
        tenant_id: str,
        session_id: str,
        query: str,
        answer_text: str,
        parsed: GroundedAnswerOutput | None = None,
    ) -> tuple[str, bool]:
        """Persist user and assistant turns in session memory and return `(summary, compacted)`."""
        if self.memory_manager is None:
            return "", False

        before_state: SessionState = await self.memory_manager.get_context(tenant_id, session_id)
        prev_compactions = before_state.compacted_count

        params = inspect.signature(self.memory_manager.add_turn).parameters
        kwargs: dict[str, Any] = {
            "user_query": query,
            "assistant_answer": answer_text,
        }
        if parsed is not None:
            if "user_pinned" in params:
                kwargs["user_pinned"] = parsed.pin_user_message
            if "user_metadata" in params and parsed.pin_user_message and parsed.pin_reason:
                kwargs["user_metadata"] = {"pin_reason": parsed.pin_reason}

        updated: SessionState = await self.memory_manager.add_turn(tenant_id, session_id, **kwargs)
        compacted = updated.compacted_count > prev_compactions
        return updated.summary, compacted


__all__ = ["AnswerSynthesizer"]
