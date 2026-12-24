"""Thread-safe in-memory session store for unit tests and lightweight runs."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime

from gateway.exceptions import MemoryValidationError, TenantIsolationError

from .models import MemoryMessage, SessionState


def _validate_keys(tenant_id: str, session_id: str) -> tuple[str, str]:
    clean_tenant = tenant_id.strip() if isinstance(tenant_id, str) else ""
    if not clean_tenant:
        raise TenantIsolationError("tenant_id is required and cannot be empty.")
    clean_session = session_id.strip() if isinstance(session_id, str) else ""
    if not clean_session:
        raise MemoryValidationError("session_id is required and cannot be empty.")
    return clean_tenant, clean_session


def _clone_state(state: SessionState) -> SessionState:
    return SessionState(
        tenant_id=state.tenant_id,
        session_id=state.session_id,
        summary=state.summary,
        summary_tokens=state.summary_tokens,
        messages=[msg.model_copy(deep=True) for msg in state.messages],
        total_tokens=state.total_tokens,
        compacted_count=state.compacted_count,
        updated_at=state.updated_at,
    )


class InMemorySessionStore:
    """Tenant-isolated in-memory session persistence implementing SessionStoreProtocol."""

    def __init__(self) -> None:
        self._sessions: dict[tuple[str, str], SessionState] = {}
        self._lock = asyncio.Lock()

    async def initialize_schema(self) -> None:
        return None

    async def get_session_state(self, tenant_id: str, session_id: str) -> SessionState:
        clean_tenant, clean_session = _validate_keys(tenant_id, session_id)
        async with self._lock:
            existing = self._sessions.get((clean_tenant, clean_session))
            if existing is None:
                return SessionState(tenant_id=clean_tenant, session_id=clean_session)
            return _clone_state(existing)

    async def append_messages(
        self,
        tenant_id: str,
        session_id: str,
        messages: list[MemoryMessage],
    ) -> SessionState:
        clean_tenant, clean_session = _validate_keys(tenant_id, session_id)
        key = (clean_tenant, clean_session)
        async with self._lock:
            state = self._sessions.get(key)
            if state is None:
                state = SessionState(tenant_id=clean_tenant, session_id=clean_session)
                self._sessions[key] = state

            for msg in messages:
                state.messages.append(
                    msg.model_copy(
                        update={"tenant_id": clean_tenant, "session_id": clean_session},
                        deep=True,
                    )
                )

            state.total_tokens = sum(m.token_count for m in state.messages) + state.summary_tokens
            state.updated_at = datetime.now(UTC)
            return _clone_state(state)

    async def replace_compacted_session(
        self,
        tenant_id: str,
        session_id: str,
        summary: str,
        retained_messages: list[MemoryMessage],
        compaction_count: int,
        summary_tokens: int = 0,
        *,
        dropped_message_ids: Sequence[str] | None = None,
    ) -> SessionState:
        clean_tenant, clean_session = _validate_keys(tenant_id, session_id)
        key = (clean_tenant, clean_session)
        copied_retained = [
            m.model_copy(
                update={"tenant_id": clean_tenant, "session_id": clean_session},
                deep=True,
            )
            for m in retained_messages
        ]
        safe_summary_tokens = max(0, int(summary_tokens))
        async with self._lock:
            existing = self._sessions.get(key)
            if dropped_message_ids is not None and existing is not None:
                dropped_set = set(dropped_message_ids)
                retained_set = {m.id for m in copied_retained}
                concurrent_new = [
                    m.model_copy(deep=True)
                    for m in existing.messages
                    if m.id not in dropped_set and m.id not in retained_set
                ]
                merged_messages = [*copied_retained, *concurrent_new]
            else:
                merged_messages = copied_retained

            new_state = SessionState(
                tenant_id=clean_tenant,
                session_id=clean_session,
                summary=summary,
                summary_tokens=safe_summary_tokens,
                messages=merged_messages,
                total_tokens=sum(m.token_count for m in merged_messages) + safe_summary_tokens,
                compacted_count=compaction_count,
                updated_at=datetime.now(UTC),
            )
            self._sessions[key] = new_state
            return _clone_state(new_state)


__all__ = ["InMemorySessionStore"]
