"""Bounded session memory manager with 50% unpinned compaction and Jinja2 summarization."""

from __future__ import annotations

import asyncio
import inspect
import logging
import math
from typing import Any, Literal

from core.config import get_settings
from gateway.exceptions import MemoryValidationError, TenantIsolationError
from gateway.llm import ChatMessage, LLMProviderManager
from gateway.observability import ObservabilityEvent, get_logger, safe_log
from prompts import PromptTemplateManager

from .models import MemoryMessage, SessionState
from .protocol import SessionStoreProtocol
from .token_counter import TokenCounter, get_default_token_counter

_logger = get_logger("atlas.memory")


def _extractive_summary(existing_summary: str, dropped_messages: list[MemoryMessage]) -> str:
    """Deterministic fallback summary when no LLM service is available or summarization fails."""
    lines: list[str] = []
    if existing_summary.strip():
        lines.append(existing_summary.strip())
    for msg in dropped_messages:
        snippet = " ".join(msg.content.split())
        if len(snippet) > 180:
            snippet = snippet[:177] + "..."
        lines.append(f"- {msg.role}: {snippet}")
    return "\n".join(lines).strip()


class SessionMemoryManager:
    """Manages per-(tenant_id, session_id) conversation history within hard message/token caps."""

    def __init__(
        self,
        store: SessionStoreProtocol,
        llm_service: LLMProviderManager | None = None,
        *,
        token_counter: TokenCounter | None = None,
        prompt_manager: PromptTemplateManager | None = None,
        max_messages: int | None = None,
        max_tokens: int | None = None,
        compact_ratio: float | None = None,
        summary_max_tokens: int | None = None,
    ) -> None:
        settings = get_settings()
        self.store = store
        self.llm_service = llm_service
        self.token_counter: TokenCounter = token_counter or get_default_token_counter()
        self.prompt_manager = prompt_manager or PromptTemplateManager()
        self.max_messages = (
            max_messages if max_messages is not None else settings.session_max_messages
        )
        self.max_tokens = max_tokens if max_tokens is not None else settings.session_max_tokens
        self.compact_ratio = (
            compact_ratio if compact_ratio is not None else settings.session_compact_ratio
        )
        self.summary_max_tokens = (
            summary_max_tokens
            if summary_max_tokens is not None
            else settings.session_summary_max_tokens
        )
        if self.max_messages <= 0:
            raise ValueError("max_messages must be greater than 0.")
        if self.max_tokens <= 0:
            raise ValueError("max_tokens must be greater than 0.")
        if not (0.0 < self.compact_ratio <= 1.0):
            raise ValueError("compact_ratio must be in (0.0, 1.0].")
        if self.summary_max_tokens <= 0:
            raise ValueError("summary_max_tokens must be greater than 0.")
        self._session_locks: dict[tuple[str, str], asyncio.Lock] = {}

    def _get_session_lock(self, tenant_id: str, session_id: str) -> asyncio.Lock:
        key = (tenant_id, session_id)
        lock = self._session_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._session_locks[key] = lock
        return lock

    @staticmethod
    def _validate_keys(tenant_id: str, session_id: str) -> tuple[str, str]:
        clean_tenant = tenant_id.strip() if isinstance(tenant_id, str) else ""
        if not clean_tenant:
            raise TenantIsolationError("tenant_id is required and cannot be empty.")
        clean_session = session_id.strip() if isinstance(session_id, str) else ""
        if not clean_session:
            raise MemoryValidationError("session_id is required and cannot be empty.")
        return clean_tenant, clean_session

    async def get_context(self, tenant_id: str, session_id: str) -> SessionState:
        """Retrieve current session state (summary + active messages) for (tenant_id, session_id)."""
        clean_tenant, clean_session = self._validate_keys(tenant_id, session_id)
        return await self.store.get_session_state(clean_tenant, clean_session)

    async def add_message(
        self,
        tenant_id: str,
        session_id: str,
        role: Literal["system", "user", "assistant", "tool"],
        content: str,
        *,
        pinned: bool = False,
        metadata: dict[str, Any] | None = None,
    ) -> SessionState:
        """Append a single message turn and compact history if bounds are exceeded."""
        if not isinstance(content, str) or not content.strip():
            raise MemoryValidationError("Message content cannot be empty.")
        if pinned and role == "system":
            raise MemoryValidationError("System messages cannot be pinned.")
        msg = MemoryMessage(role=role, content=content, pinned=pinned, metadata=metadata or {})
        return await self.add_messages(tenant_id, session_id, [msg])

    async def add_turn(
        self,
        tenant_id: str,
        session_id: str,
        user_message: str | None = None,
        assistant_message: str | None = None,
        *,
        user_query: str | None = None,
        assistant_answer: str | None = None,
        user_pinned: bool = False,
        assistant_pinned: bool = False,
        metadata: dict[str, Any] | None = None,
        user_metadata: dict[str, Any] | None = None,
        assistant_metadata: dict[str, Any] | None = None,
    ) -> SessionState:
        """Append a user + assistant conversation turn and compact if bounds are exceeded."""
        resolved_user = user_query if user_query is not None else (user_message or "")
        resolved_assistant = (
            assistant_answer if assistant_answer is not None else (assistant_message or "")
        )
        if not resolved_user.strip() or not resolved_assistant.strip():
            raise MemoryValidationError("user_query and assistant_answer cannot be empty.")

        base_meta = dict(metadata) if metadata else {}
        merged_user_meta = {**base_meta, **(user_metadata or {})}
        merged_assistant_meta = {**base_meta, **(assistant_metadata or {})}
        clean_tenant = tenant_id.strip() if isinstance(tenant_id, str) else ""
        clean_session = session_id.strip() if isinstance(session_id, str) else ""
        turns = [
            MemoryMessage(
                tenant_id=clean_tenant,
                session_id=clean_session,
                role="user",
                content=resolved_user,
                pinned=user_pinned,
                metadata=merged_user_meta,
            ),
            MemoryMessage(
                tenant_id=clean_tenant,
                session_id=clean_session,
                role="assistant",
                content=resolved_assistant,
                pinned=assistant_pinned,
                metadata=merged_assistant_meta,
            ),
        ]
        return await self.add_messages(tenant_id, session_id, turns)

    async def add_messages(
        self,
        tenant_id: str,
        session_id: str,
        messages: list[MemoryMessage],
    ) -> SessionState:
        """Append messages, compute token counts, and trigger compaction when limits are exceeded."""
        clean_tenant, clean_session = self._validate_keys(tenant_id, session_id)
        if not messages:
            return await self.store.get_session_state(clean_tenant, clean_session)

        counted: list[MemoryMessage] = []
        for msg in messages:
            if not msg.content.strip():
                raise MemoryValidationError("Message content cannot be empty.")
            if msg.pinned and msg.role == "system":
                raise MemoryValidationError("System messages cannot be pinned.")
            tok = msg.token_count if msg.token_count > 0 else self.token_counter.count_message(msg)
            counted.append(msg.model_copy(update={"token_count": tok}))

        async with self._get_session_lock(clean_tenant, clean_session):
            state = await self.store.append_messages(clean_tenant, clean_session, counted)
            if len(state.messages) <= self.max_messages and state.total_tokens <= self.max_tokens:
                return state

            return await self._compact_session(state)

    def _select_dropped_indices(self, state: SessionState) -> set[int]:
        """Select oldest unpinned indices covering compact_ratio while retaining all pinned items."""
        msgs = state.messages
        unpinned = [(idx, msg) for idx, msg in enumerate(msgs) if not msg.pinned]
        if not unpinned:
            return set()

        total_msg_count = len(msgs)
        pinned_tokens = sum(msg.token_count for msg in msgs if msg.pinned)
        unpinned_tokens = sum(msg.token_count for _, msg in unpinned)

        target_drop_count = max(1, math.ceil(len(unpinned) * self.compact_ratio))
        target_drop_tokens = max(1, int(unpinned_tokens * self.compact_ratio))
        token_triggered = state.total_tokens > self.max_tokens

        # Keep headroom for summary_tokens inside max_tokens when compacting
        budget_with_summary = max(
            0, self.max_tokens - min(self.summary_max_tokens, self.max_tokens // 2)
        )

        dropped_indices: set[int] = set()
        dropped_tokens = 0

        for pos, (orig_idx, msg) in enumerate(unpinned):
            # Preserve at least one recent unpinned turn when possible and bounds are already met
            if pos == len(unpinned) - 1 and dropped_indices:
                remaining_count = total_msg_count - len(dropped_indices)
                remaining_tokens = pinned_tokens + (unpinned_tokens - dropped_tokens)
                if remaining_count <= self.max_messages and remaining_tokens <= budget_with_summary:
                    break

            dropped_indices.add(orig_idx)
            dropped_tokens += msg.token_count

            remaining_count = total_msg_count - len(dropped_indices)
            remaining_tokens = pinned_tokens + (unpinned_tokens - dropped_tokens)

            count_satisfied = len(dropped_indices) >= target_drop_count
            token_satisfied = (not token_triggered) or (dropped_tokens >= target_drop_tokens)
            bounds_satisfied = (
                remaining_count <= self.max_messages and remaining_tokens <= budget_with_summary
            )
            if count_satisfied and token_satisfied and bounds_satisfied:
                break

        return dropped_indices

    def _bound_summary_tokens(self, summary_text: str) -> tuple[str, int]:
        """Truncate summary text cleanly if it exceeds summary_max_tokens."""
        clean = summary_text.strip()
        if not clean:
            return "", 0

        tokens = self.token_counter.count(clean)
        if tokens <= self.summary_max_tokens:
            return clean, tokens

        words = clean.split()
        if not words:
            return "", 0

        low, high = 1, len(words)
        best = words[0]
        while low <= high:
            mid = (low + high) // 2
            candidate = " ".join(words[:mid])
            if self.token_counter.count(candidate) <= self.summary_max_tokens:
                best = candidate
                low = mid + 1
            else:
                high = mid - 1

        return best, self.token_counter.count(best)

    async def _summarize_dropped(
        self,
        existing_summary: str,
        dropped_messages: list[MemoryMessage],
    ) -> tuple[str, int, int, int, int, float]:
        if self.llm_service is not None:
            sys_prompt, user_prompt = self.prompt_manager.render_memory_summary_prompts(
                existing_summary=existing_summary,
                dropped_messages=dropped_messages,
                max_tokens=self.summary_max_tokens,
            )
            prompt_messages = [
                ChatMessage(role="system", content=sys_prompt),
                ChatMessage(role="user", content=user_prompt),
            ]
            try:
                resp = await self.llm_service.complete(
                    prompt_messages,
                    max_tokens=self.summary_max_tokens,
                )
                usage = getattr(resp, "usage", None)
                prompt_tok = int(getattr(usage, "prompt_tokens", 0) or 0)
                comp_tok = int(getattr(usage, "completion_tokens", 0) or 0)
                tot_tok = int(getattr(usage, "total_tokens", 0) or (prompt_tok + comp_tok))
                cost_usd = float(getattr(usage, "cost_usd", 0.0) or 0.0)
                summary = resp.content.strip()
                if summary:
                    bounded, bounded_tokens = self._bound_summary_tokens(summary)
                    return bounded, bounded_tokens, prompt_tok, comp_tok, tot_tok, cost_usd
            except Exception as err:
                safe_log(
                    _logger,
                    logging.WARNING,
                    f"LLM summarization failed; using extractive fallback: {err}",
                    event=ObservabilityEvent.MEMORY_COMPACTION_FAILED,
                )

        fallback = _extractive_summary(existing_summary, dropped_messages)
        bounded, bounded_tokens = self._bound_summary_tokens(fallback)
        return bounded, bounded_tokens, 0, 0, 0, 0.0

    async def _compact_session(self, state: SessionState) -> SessionState:
        dropped_indices = self._select_dropped_indices(state)
        if not dropped_indices:
            return state

        dropped = [m for idx, m in enumerate(state.messages) if idx in dropped_indices]
        retained = [m for idx, m in enumerate(state.messages) if idx not in dropped_indices]

        safe_log(
            _logger,
            logging.INFO,
            "Starting session memory compaction",
            event=ObservabilityEvent.MEMORY_COMPACTION_START,
            tenant_id=state.tenant_id,
            session_id=state.session_id,
            dropped_count=len(dropped),
            retained_count=len(retained),
        )

        (
            new_summary,
            summary_tokens,
            comp_prompt_tok,
            comp_completion_tok,
            comp_total_tok,
            comp_cost_usd,
        ) = await self._summarize_dropped(state.summary, dropped)

        replace_params = inspect.signature(self.store.replace_compacted_session).parameters
        if "dropped_message_ids" in replace_params:
            compacted = await self.store.replace_compacted_session(
                state.tenant_id,
                state.session_id,
                new_summary,
                retained,
                state.compacted_count + 1,
                summary_tokens=summary_tokens,
                dropped_message_ids=[m.id for m in dropped],
            )
        else:
            compacted = await self.store.replace_compacted_session(
                state.tenant_id,
                state.session_id,
                new_summary,
                retained,
                state.compacted_count + 1,
                summary_tokens=summary_tokens,
            )

        compacted = compacted.model_copy(
            update={
                "last_compaction_prompt_tokens": comp_prompt_tok,
                "last_compaction_completion_tokens": comp_completion_tok,
                "last_compaction_tokens": comp_total_tok,
                "last_compaction_cost_usd": round(comp_cost_usd, 8),
            }
        )

        safe_log(
            _logger,
            logging.INFO,
            "Completed session memory compaction",
            event=ObservabilityEvent.MEMORY_COMPACTION_SUCCESS,
            tenant_id=state.tenant_id,
            session_id=state.session_id,
            compacted_count=compacted.compacted_count,
            summary_tokens=compacted.summary_tokens,
            total_tokens=compacted.total_tokens,
        )
        return compacted


__all__ = ["SessionMemoryManager"]
