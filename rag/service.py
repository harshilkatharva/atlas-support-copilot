"""Grounded RAG chat orchestration with versioned prompts, XML isolation, and pinning."""

from __future__ import annotations

import inspect
import json
import logging
import re
import time
from collections.abc import AsyncIterator
from typing import Any, Literal

from pydantic import ValidationError

from app.schemas import ChatResponse, Citation
from core.config import get_settings
from gateway.exceptions import sanitize_public_error_message
from gateway.llm import ChatMessage, LLMProviderManager
from gateway.observability import ObservabilityEvent, get_logger, safe_log
from guardrails import GuardrailService
from memory.manager import SessionMemoryManager
from memory.models import SessionState
from prompts import PromptTemplateManager
from retrieval.models import RetrievalQuery, RetrievalResponse, RetrievalResult
from retrieval.sanitizer import format_untrusted_source_block
from retrieval.service import RetrievalService

from .models import GroundedAnswerOutput

_logger = get_logger("atlas.rag.service")

_INSUFFICIENT_PREFIX_RE = re.compile(r"^\s*INSUFFICIENT_CONTEXT\s*:?\s*", re.IGNORECASE)
_FALLBACK_WORD_RE = re.compile(r"[a-z0-9][a-z0-9_\-]{3,}", re.IGNORECASE)
_CITATIONS_MARKER = "<citations_json>"
_CITATIONS_TRAILER_RE = re.compile(
    r"\s*<citations_json>(.*?)</citations_json>\s*$",
    re.IGNORECASE | re.DOTALL,
)
_CITATIONS_OPEN_RE = re.compile(r"\s*<citations_json>.*$", re.IGNORECASE | re.DOTALL)


def _split_clean_stream_text(pending: str) -> tuple[str, str, bool]:
    """Emit safe answer text before a trailing <citations_json> metadata block."""
    lowered = pending.lower()
    idx = lowered.find(_CITATIONS_MARKER)
    if idx != -1:
        return pending[:idx].rstrip("\r\n"), pending[idx:], True

    max_prefix = min(len(pending), len(_CITATIONS_MARKER) - 1)
    for size in range(max_prefix, 0, -1):
        if lowered.endswith(_CITATIONS_MARKER[:size]):
            return pending[:-size], pending[-size:], False

    return pending, "", False


def _extract_stream_citations_trailer(raw_text: str) -> tuple[str, list[str]]:
    """Strip any trailing <citations_json>...</citations_json> block and return cited_chunk_ids."""
    cited_chunk_ids: list[str] = []
    match = _CITATIONS_TRAILER_RE.search(raw_text)
    if match is not None:
        raw_json = match.group(1).strip()
        try:
            payload = json.loads(raw_json)
            if isinstance(payload, dict):
                raw_ids = payload.get("cited_chunk_ids")
                if isinstance(raw_ids, list):
                    cited_chunk_ids = [str(item).strip() for item in raw_ids if str(item).strip()]
        except (ValueError, TypeError):
            cited_chunk_ids = []
        clean_text = _CITATIONS_TRAILER_RE.sub("", raw_text).strip()
        return clean_text, cited_chunk_ids

    clean_text = _CITATIONS_OPEN_RE.sub("", raw_text).strip()
    return clean_text, cited_chunk_ids


def _detect_insufficient_prefix(raw_answer: str) -> tuple[str, bool]:
    """Detect explicit INSUFFICIENT_CONTEXT: prefix in plain-text streaming or fallback outputs."""
    stripped = raw_answer.strip()
    if _INSUFFICIENT_PREFIX_RE.match(stripped):
        cleaned = _INSUFFICIENT_PREFIX_RE.sub("", stripped, count=1).strip()
        if not cleaned:
            cleaned = (
                "The tenant knowledge base does not contain sufficient information "
                "to answer this question."
            )
        return cleaned, True
    return stripped, False


def _fallback_chunks_used(
    answer_text: str,
    candidates: list[RetrievalResult],
) -> list[RetrievalResult]:
    """Keep only fallback chunks whose doc_id or meaningful terms actually ground `answer_text`."""
    lowered_answer = answer_text.lower()
    matched_by_doc = [
        item for item in candidates if item.doc_id and item.doc_id.lower() in lowered_answer
    ]
    if matched_by_doc:
        return matched_by_doc

    answer_tokens = {tok.lower() for tok in _FALLBACK_WORD_RE.findall(answer_text)}
    if not answer_tokens:
        return []

    grounded: list[RetrievalResult] = []
    for item in candidates:
        chunk_text = f"{item.section} {item.content}"
        chunk_tokens = {tok.lower() for tok in _FALLBACK_WORD_RE.findall(chunk_text)}
        overlap = answer_tokens & chunk_tokens
        if len(overlap) >= 2 or any(len(tok) >= 5 for tok in overlap):
            grounded.append(item)
    return grounded[:3]


def build_grounded_citations(
    answer_text: str,
    retrieved: list[RetrievalResult],
    cited_chunk_ids: list[str] | None = None,
    *,
    allow_fallback: bool = True,
    min_relevance_score: float = 0.0,
) -> list[Citation]:
    """Resolve and deduplicate Citation objects matching cited chunk IDs or retrieved context."""
    if not retrieved:
        return []

    cleaned_ids = [cid.strip() for cid in (cited_chunk_ids or []) if cid and cid.strip()]
    selected: list[RetrievalResult]
    if cleaned_ids:
        by_chunk_id = {item.chunk_id: item for item in retrieved if item.chunk_id}
        selected = [by_chunk_id[cid] for cid in cleaned_ids if cid in by_chunk_id]
    elif allow_fallback:
        effective_min = max(0.0, float(min_relevance_score))
        relevant = [
            item for item in retrieved if item.score is None or float(item.score) >= effective_min
        ]
        if not relevant:
            return []
        selected = _fallback_chunks_used(answer_text, relevant)
    else:
        return []

    citations: list[Citation] = []
    seen_keys: set[str | tuple[str, str, str]] = set()
    for item in selected:
        dedupe_key: str | tuple[str, str, str] = (
            item.chunk_id if item.chunk_id else (item.doc_id, item.section, item.version)
        )
        if dedupe_key in seen_keys:
            continue
        seen_keys.add(dedupe_key)
        citations.append(
            Citation(
                doc_id=item.doc_id,
                section=item.section,
                version=item.version,
                chunk_id=item.chunk_id,
                source_path=item.source_path,
                score=item.score,
            )
        )
    return citations


def supports_kwarg(callable_obj: Any, name: str) -> bool:
    """Return True if `callable_obj` accepts keyword argument `name` explicitly or via `**kwargs`."""
    params = inspect.signature(callable_obj).parameters
    return name in params or any(
        param.kind == inspect.Parameter.VAR_KEYWORD for param in params.values()
    )


def build_turn_persistence_kwargs(
    add_turn_fn: Any,
    *,
    query: str,
    answer_text: str,
    citations: list[Citation] | None = None,
    user_pinned: bool = False,
    pin_reason: str = "",
) -> dict[str, Any]:
    """Build compatibility-checked keyword arguments for `SessionMemoryManager.add_turn`."""
    kwargs: dict[str, Any] = {
        "user_query": query,
        "assistant_answer": answer_text,
    }
    if supports_kwarg(add_turn_fn, "user_pinned"):
        kwargs["user_pinned"] = user_pinned
    if supports_kwarg(add_turn_fn, "user_metadata") and user_pinned and pin_reason:
        kwargs["user_metadata"] = {"pin_reason": pin_reason}
    if supports_kwarg(add_turn_fn, "assistant_metadata") and citations:
        kwargs["assistant_metadata"] = {"citations": [c.model_dump(mode="json") for c in citations]}
    return kwargs


_build_grounded_citations = build_grounded_citations


def parse_structured_output(
    parsed: Any,
    raw_content: str,
) -> GroundedAnswerOutput:
    """Parse structured GroundedAnswerOutput or fall back to abstention prefix detection."""
    if isinstance(parsed, GroundedAnswerOutput):
        return parsed.model_copy(update={"answer": parsed.answer.strip()})

    stripped = raw_content.strip()
    if stripped.startswith("{"):
        try:
            loaded = GroundedAnswerOutput.model_validate_json(stripped)
            return loaded.model_copy(update={"answer": loaded.answer.strip()})
        except (ValidationError, ValueError):
            pass

    cleaned_text, abstained = _detect_insufficient_prefix(raw_content)
    return GroundedAnswerOutput(
        answer=cleaned_text,
        sufficient_context=not abstained,
        pin_user_message=False,
        pin_reason="",
    )


_parse_structured_output = parse_structured_output


class RAGChatService:
    """Coordinates tenant-isolated retrieval, versioned prompts, memory, and grounded answers."""

    def __init__(
        self,
        retrieval_service: RetrievalService,
        llm_service: LLMProviderManager,
        memory_manager: SessionMemoryManager,
        *,
        prompt_manager: PromptTemplateManager | None = None,
        min_relevance_score: float | None = None,
        guardrail_service: Any | None = None,
    ) -> None:
        settings = get_settings()
        self.retrieval_service = retrieval_service
        self.llm_service = llm_service
        self.memory_manager = memory_manager
        self.prompt_manager = prompt_manager or PromptTemplateManager()
        self.guardrail_service = guardrail_service or GuardrailService()
        self.min_relevance_score = (
            min_relevance_score
            if min_relevance_score is not None
            else settings.rag_min_relevance_score
        )

    def _redact_turn_text(self, query: str, answer_text: str) -> tuple[str, str, bool]:
        if self.guardrail_service is None:
            return query, answer_text, False
        safe_query = self.guardrail_service.inspect_output(query).redacted_text if query else query
        checked_ans = self.guardrail_service.inspect_output(answer_text)
        return safe_query, checked_ans.redacted_text, bool(checked_ans.redacted)

    def _has_supporting_context(self, retrieval_resp: RetrievalResponse) -> bool:
        if not retrieval_resp.results:
            return False
        if self.min_relevance_score <= 0.0:
            return True
        return any(item.score >= self.min_relevance_score for item in retrieval_resp.results)

    def _build_messages(
        self,
        *,
        tenant_id: str,
        query: str,
        session_state: SessionState,
        retrieved: list[RetrievalResult],
        structured_output: bool = True,
    ) -> list[ChatMessage]:
        context_blocks = "\n\n".join(format_untrusted_source_block(item) for item in retrieved)
        sys_prompt, user_prompt = self.prompt_manager.render_rag_chat_prompts(
            tenant_id=tenant_id,
            query=query,
            context=context_blocks,
            session_summary=session_state.summary,
            structured_output=structured_output,
        )
        messages: list[ChatMessage] = [ChatMessage(role="system", content=sys_prompt)]
        for turn in session_state.messages:
            if turn.role in {"user", "assistant"}:
                messages.append(
                    ChatMessage(role=turn.role, content=turn.content, pinned=turn.pinned)
                )
        messages.append(ChatMessage(role="user", content=user_prompt))
        return messages

    async def _persist_turn(
        self,
        *,
        tenant_id: str,
        session_id: str,
        query: str,
        answer_text: str,
        citations: list[Citation] | None = None,
        user_pinned: bool = False,
        pin_reason: str = "",
    ) -> SessionState:
        kwargs = build_turn_persistence_kwargs(
            self.memory_manager.add_turn,
            query=query,
            answer_text=answer_text,
            citations=citations,
            user_pinned=user_pinned,
            pin_reason=pin_reason,
        )
        return await self.memory_manager.add_turn(tenant_id, session_id, **kwargs)

    @staticmethod
    def _build_abstention_response(
        *,
        request_id: str,
        tenant_id: str,
        session_id: str,
        answer: str,
        guardrail_triggered: bool,
        retrieval_resp: RetrievalResponse,
        updated_state: SessionState,
        prev_compactions: int,
        latency_ms: float,
    ) -> ChatResponse:
        is_compacted = updated_state.compacted_count > prev_compactions
        emb_cost = float(getattr(retrieval_resp, "embedding_cost_usd", 0.0) or 0.0)
        emb_prompt_tok = int(getattr(retrieval_resp, "embedding_prompt_tokens", 0) or 0)
        comp_prompt_tok = int(getattr(updated_state, "last_compaction_prompt_tokens", 0) or 0)
        comp_comp_tok = int(getattr(updated_state, "last_compaction_completion_tokens", 0) or 0)
        comp_cost = float(getattr(updated_state, "last_compaction_cost_usd", 0.0) or 0.0)
        return ChatResponse(
            request_id=request_id,
            tenant_id=tenant_id,
            session_id=session_id,
            answer=answer,
            citations=[],
            abstained=True,
            tokens_used=emb_prompt_tok + comp_prompt_tok + comp_comp_tok,
            prompt_tokens=emb_prompt_tok + comp_prompt_tok,
            completion_tokens=comp_comp_tok,
            cost_usd=round(emb_cost + comp_cost, 8),
            guardrail_triggered=guardrail_triggered,
            session_summary=updated_state.summary,
            compacted=is_compacted,
            session_compacted=is_compacted,
            degraded_to_sparse=retrieval_resp.degraded_to_sparse,
            latency_ms=latency_ms,
        )

    @staticmethod
    def _log_chat_start(*, request_id: str, tenant_id: str, session_id: str, stream: bool) -> None:
        safe_log(
            _logger,
            logging.INFO,
            "Starting RAG chat request",
            event=ObservabilityEvent.CHAT_REQUEST_START,
            request_id=request_id,
            tenant_id=tenant_id,
            session_id=session_id,
            stream=stream,
        )

    @staticmethod
    def _log_chat_success(
        *,
        request_id: str,
        tenant_id: str,
        session_id: str,
        abstained: bool,
        user_pinned: bool,
        citation_count: int,
        latency_ms: float,
        stream: bool,
    ) -> None:
        safe_log(
            _logger,
            logging.INFO,
            "Completed RAG chat request",
            event=ObservabilityEvent.CHAT_REQUEST_SUCCESS,
            request_id=request_id,
            tenant_id=tenant_id,
            session_id=session_id,
            abstained=abstained,
            user_pinned=user_pinned,
            citation_count=citation_count,
            latency_ms=latency_ms,
            stream=stream,
        )

    async def answer(
        self,
        *,
        tenant_id: str,
        session_id: str,
        query: str,
        request_id: str = "",
        top_k: int = 5,
        search_mode: Literal["dense", "sparse", "hybrid"] = "hybrid",
        include_superseded: bool = False,
    ) -> ChatResponse:
        """Execute non-streaming grounded RAG chat and update session memory."""
        start_time = time.perf_counter()
        self._log_chat_start(
            request_id=request_id,
            tenant_id=tenant_id,
            session_id=session_id,
            stream=False,
        )

        session_state = await self.memory_manager.get_context(tenant_id, session_id)
        prev_compactions = session_state.compacted_count

        retrieval_resp = await self.retrieval_service.search(
            RetrievalQuery(
                tenant_id=tenant_id,
                query=query,
                top_k=top_k,
                search_mode=search_mode,
                include_superseded=include_superseded,
            )
        )

        if not self._has_supporting_context(retrieval_resp):
            abstention_msg = (
                f"The {tenant_id} knowledge base does not contain sufficient information "
                "to answer this question."
            )
            safe_query, safe_abstention, abstention_redacted = self._redact_turn_text(
                query, abstention_msg
            )
            updated_state = await self._persist_turn(
                tenant_id=tenant_id,
                session_id=session_id,
                query=safe_query,
                answer_text=safe_abstention,
            )
            latency_ms = round((time.perf_counter() - start_time) * 1000, 2)
            self._log_chat_success(
                request_id=request_id,
                tenant_id=tenant_id,
                session_id=session_id,
                abstained=True,
                user_pinned=False,
                citation_count=0,
                latency_ms=latency_ms,
                stream=False,
            )
            return self._build_abstention_response(
                request_id=request_id,
                tenant_id=tenant_id,
                session_id=session_id,
                answer=safe_abstention,
                guardrail_triggered=abstention_redacted,
                retrieval_resp=retrieval_resp,
                updated_state=updated_state,
                prev_compactions=prev_compactions,
                latency_ms=latency_ms,
            )

        messages = self._build_messages(
            tenant_id=tenant_id,
            query=query,
            session_state=session_state,
            retrieved=retrieval_resp.results,
            structured_output=True,
        )
        complete_params = inspect.signature(self.llm_service.complete).parameters
        if "response_schema" in complete_params:
            llm_resp = await self.llm_service.complete(
                messages,
                response_schema=GroundedAnswerOutput,
            )
        else:
            llm_resp = await self.llm_service.complete(messages)

        structured = _parse_structured_output(getattr(llm_resp, "parsed", None), llm_resp.content)
        abstained = not structured.sufficient_context
        safe_query, cleaned_answer, answer_redacted = self._redact_turn_text(
            query, structured.answer
        )
        user_pinned = bool(structured.pin_user_message)
        pin_reason = structured.pin_reason.strip() if user_pinned else ""
        citations = _build_grounded_citations(
            cleaned_answer,
            retrieval_resp.results,
            cited_chunk_ids=structured.cited_chunk_ids,
            allow_fallback=not abstained,
            min_relevance_score=self.min_relevance_score,
        )

        updated_state = await self._persist_turn(
            tenant_id=tenant_id,
            session_id=session_id,
            query=safe_query,
            answer_text=cleaned_answer,
            citations=citations,
            user_pinned=user_pinned,
            pin_reason=pin_reason,
        )
        latency_ms = round((time.perf_counter() - start_time) * 1000, 2)
        self._log_chat_success(
            request_id=request_id,
            tenant_id=tenant_id,
            session_id=session_id,
            abstained=abstained,
            user_pinned=user_pinned,
            citation_count=len(citations),
            latency_ms=latency_ms,
            stream=False,
        )
        is_compacted = updated_state.compacted_count > prev_compactions
        usage = getattr(llm_resp, "usage", None)
        emb_cost = float(getattr(retrieval_resp, "embedding_cost_usd", 0.0) or 0.0)
        emb_prompt_tok = int(getattr(retrieval_resp, "embedding_prompt_tokens", 0) or 0)
        comp_prompt_tok = int(getattr(updated_state, "last_compaction_prompt_tokens", 0) or 0)
        comp_comp_tok = int(getattr(updated_state, "last_compaction_completion_tokens", 0) or 0)
        comp_cost = float(getattr(updated_state, "last_compaction_cost_usd", 0.0) or 0.0)
        prompt_tok = int(getattr(usage, "prompt_tokens", 0) or 0) + emb_prompt_tok + comp_prompt_tok
        comp_tok = int(getattr(usage, "completion_tokens", 0) or 0) + comp_comp_tok
        total_tok = (
            int(getattr(usage, "total_tokens", 0) or 0)
            + emb_prompt_tok
            + comp_prompt_tok
            + comp_comp_tok
        )
        total_cost = round(float(getattr(usage, "cost_usd", 0.0) or 0.0) + emb_cost + comp_cost, 8)
        return ChatResponse(
            request_id=request_id,
            tenant_id=tenant_id,
            session_id=session_id,
            answer=cleaned_answer,
            citations=citations,
            abstained=abstained,
            tokens_used=total_tok,
            prompt_tokens=prompt_tok,
            completion_tokens=comp_tok,
            cost_usd=total_cost,
            model=str(getattr(llm_resp, "model", "") or ""),
            provider=str(getattr(llm_resp, "provider", "") or ""),
            fallback_used=bool(getattr(llm_resp, "fallback_used", False)),
            guardrail_triggered=answer_redacted,
            session_summary=updated_state.summary,
            compacted=is_compacted,
            session_compacted=is_compacted,
            degraded_to_sparse=retrieval_resp.degraded_to_sparse,
            user_pinned=user_pinned,
            pin_reason=pin_reason,
            latency_ms=latency_ms,
        )

    async def stream_answer(
        self,
        *,
        tenant_id: str,
        session_id: str,
        query: str,
        request_id: str = "",
        top_k: int = 5,
        search_mode: Literal["dense", "sparse", "hybrid"] = "hybrid",
        include_superseded: bool = False,
    ) -> AsyncIterator[dict[str, Any]]:
        """Stream SSE event dicts ('token', 'citation', 'done', 'error') for a chat turn."""
        start_time = time.perf_counter()
        self._log_chat_start(
            request_id=request_id,
            tenant_id=tenant_id,
            session_id=session_id,
            stream=True,
        )
        try:
            session_state = await self.memory_manager.get_context(tenant_id, session_id)
            prev_compactions = session_state.compacted_count

            retrieval_resp = await self.retrieval_service.search(
                RetrievalQuery(
                    tenant_id=tenant_id,
                    query=query,
                    top_k=top_k,
                    search_mode=search_mode,
                    include_superseded=include_superseded,
                )
            )

            if not self._has_supporting_context(retrieval_resp):
                abstention_msg = (
                    f"The {tenant_id} knowledge base does not contain sufficient information "
                    "to answer this question."
                )
                safe_query, safe_abstention, abstention_redacted = self._redact_turn_text(
                    query, abstention_msg
                )
                updated_state = await self._persist_turn(
                    tenant_id=tenant_id,
                    session_id=session_id,
                    query=safe_query,
                    answer_text=safe_abstention,
                )
                yield {"event": "token", "data": {"delta": safe_abstention}}
                latency_ms = round((time.perf_counter() - start_time) * 1000, 2)
                self._log_chat_success(
                    request_id=request_id,
                    tenant_id=tenant_id,
                    session_id=session_id,
                    abstained=True,
                    user_pinned=False,
                    citation_count=0,
                    latency_ms=latency_ms,
                    stream=True,
                )
                done_payload = self._build_abstention_response(
                    request_id=request_id,
                    tenant_id=tenant_id,
                    session_id=session_id,
                    answer=safe_abstention,
                    guardrail_triggered=abstention_redacted,
                    retrieval_resp=retrieval_resp,
                    updated_state=updated_state,
                    prev_compactions=prev_compactions,
                    latency_ms=latency_ms,
                )
                yield {"event": "done", "data": done_payload.model_dump(mode="json")}
                return

            messages = self._build_messages(
                tenant_id=tenant_id,
                query=query,
                session_state=session_state,
                retrieved=retrieval_resp.results,
                structured_output=False,
            )

            raw_parts: list[str] = []
            prefix_buffer = ""
            prefix_flushed = False
            pending_stream = ""
            in_citations_trailer = False
            marker_lower = "insufficient_context:"
            async for delta in self.llm_service.stream(messages):
                raw_parts.append(delta)
                if in_citations_trailer:
                    continue

                if not prefix_flushed:
                    prefix_buffer += delta
                    candidate = prefix_buffer.lstrip().lower()
                    if marker_lower.startswith(candidate) and len(candidate) < len(marker_lower):
                        continue
                    cleaned_prefix = _INSUFFICIENT_PREFIX_RE.sub("", prefix_buffer, count=1)
                    prefix_flushed = True
                    pending_stream += cleaned_prefix
                else:
                    pending_stream += delta

                safe_emit, pending_stream, in_citations_trailer = _split_clean_stream_text(
                    pending_stream
                )
                if safe_emit:
                    yield {"event": "token", "data": {"delta": safe_emit}}

            if not prefix_flushed and prefix_buffer:
                cleaned_prefix = _INSUFFICIENT_PREFIX_RE.sub("", prefix_buffer, count=1)
                pending_stream += cleaned_prefix

            if not in_citations_trailer and pending_stream:
                safe_emit, pending_stream, _ = _split_clean_stream_text(pending_stream)
                if not safe_emit and pending_stream and not pending_stream.lower().startswith("<c"):
                    safe_emit = pending_stream
                elif safe_emit and pending_stream:
                    safe_emit += pending_stream
                if safe_emit:
                    yield {"event": "token", "data": {"delta": safe_emit}}

            full_raw = "".join(raw_parts)
            stripped_answer, streamed_cited_chunk_ids = _extract_stream_citations_trailer(full_raw)
            cleaned_answer, abstained = _detect_insufficient_prefix(stripped_answer)
            safe_query, cleaned_answer, answer_redacted = self._redact_turn_text(
                query, cleaned_answer
            )
            citations = _build_grounded_citations(
                cleaned_answer,
                retrieval_resp.results,
                cited_chunk_ids=streamed_cited_chunk_ids,
                allow_fallback=not abstained,
                min_relevance_score=self.min_relevance_score,
            )

            updated_state = await self._persist_turn(
                tenant_id=tenant_id,
                session_id=session_id,
                query=safe_query,
                answer_text=cleaned_answer,
                citations=citations,
            )
            latency_ms = round((time.perf_counter() - start_time) * 1000, 2)
            self._log_chat_success(
                request_id=request_id,
                tenant_id=tenant_id,
                session_id=session_id,
                abstained=abstained,
                user_pinned=False,
                citation_count=len(citations),
                latency_ms=latency_ms,
                stream=True,
            )
            is_compacted = updated_state.compacted_count > prev_compactions
            stream_usage = getattr(self.llm_service, "last_stream_usage", None)
            emb_cost = float(getattr(retrieval_resp, "embedding_cost_usd", 0.0) or 0.0)
            emb_prompt_tok = int(getattr(retrieval_resp, "embedding_prompt_tokens", 0) or 0)
            comp_prompt_tok = int(getattr(updated_state, "last_compaction_prompt_tokens", 0) or 0)
            comp_comp_tok = int(getattr(updated_state, "last_compaction_completion_tokens", 0) or 0)
            comp_cost = float(getattr(updated_state, "last_compaction_cost_usd", 0.0) or 0.0)
            prompt_tok = (
                int(getattr(stream_usage, "prompt_tokens", 0) or 0)
                + emb_prompt_tok
                + comp_prompt_tok
            )
            comp_tok = int(getattr(stream_usage, "completion_tokens", 0) or 0) + comp_comp_tok
            total_tok = (
                int(getattr(stream_usage, "total_tokens", 0) or 0)
                + emb_prompt_tok
                + comp_prompt_tok
                + comp_comp_tok
            )
            total_cost = round(
                float(getattr(stream_usage, "cost_usd", 0.0) or 0.0) + emb_cost + comp_cost, 8
            )
            done_payload = ChatResponse(
                request_id=request_id,
                tenant_id=tenant_id,
                session_id=session_id,
                answer=cleaned_answer,
                citations=citations,
                abstained=abstained,
                tokens_used=total_tok,
                prompt_tokens=prompt_tok,
                completion_tokens=comp_tok,
                cost_usd=total_cost,
                model=str(
                    getattr(self.llm_service, "last_stream_model", None)
                    or getattr(self.llm_service, "model", "")
                    or ""
                ),
                provider=str(
                    getattr(self.llm_service, "last_stream_provider", None)
                    or getattr(self.llm_service, "default_provider", "")
                    or ""
                ),
                fallback_used=bool(getattr(self.llm_service, "last_stream_fallback_used", False)),
                guardrail_triggered=answer_redacted,
                session_summary=updated_state.summary,
                compacted=is_compacted,
                session_compacted=is_compacted,
                degraded_to_sparse=retrieval_resp.degraded_to_sparse,
                latency_ms=latency_ms,
            )
            yield {"event": "done", "data": done_payload.model_dump(mode="json")}
        except Exception as err:
            safe_log(
                _logger,
                logging.ERROR,
                f"Streaming RAG chat failed: {err}",
                event=ObservabilityEvent.CHAT_REQUEST_FAILED,
                request_id=request_id,
                tenant_id=tenant_id,
                session_id=session_id,
            )
            yield {
                "event": "error",
                "data": {
                    "message": sanitize_public_error_message(err),
                    "request_id": request_id,
                },
            }


__all__ = ["RAGChatService"]
