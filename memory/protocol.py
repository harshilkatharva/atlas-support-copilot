"""Storage protocol for tenant-isolated session conversation memory."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from .models import MemoryMessage, SessionState


@runtime_checkable
class SessionStoreProtocol(Protocol):
    """Protocol implemented by in-memory and PostgreSQL session stores."""

    async def initialize_schema(self) -> None:
        """Create required backing tables, indexes, and isolation policies."""
        ...

    async def get_session_state(self, tenant_id: str, session_id: str) -> SessionState:
        """Load current active messages and summary for (tenant_id, session_id)."""
        ...

    async def append_messages(
        self,
        tenant_id: str,
        session_id: str,
        messages: list[MemoryMessage],
    ) -> SessionState:
        """Append one or more messages to (tenant_id, session_id) and return new state."""
        ...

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
        """Atomically persist updated summary, summary_tokens, and retained messages."""
        ...


__all__ = ["SessionStoreProtocol"]
