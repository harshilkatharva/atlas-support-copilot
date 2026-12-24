"""PostgreSQL session storage with strict SQL tenant isolation and RLS."""

from __future__ import annotations

import inspect
import json
import re
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, Literal, NoReturn
from uuid import uuid4

from core.config import get_settings
from gateway.exceptions import MemoryError, MemoryValidationError, TenantIsolationError

from .models import MemoryMessage, SessionState

SESSION_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS chat_sessions (
    tenant_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    summary_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    compacted_count INTEGER NOT NULL DEFAULT 0,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, session_id)
);

CREATE TABLE IF NOT EXISTS chat_messages (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    seq_index INTEGER NOT NULL DEFAULT 0,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    token_count INTEGER NOT NULL DEFAULT 0,
    pinned BOOLEAN NOT NULL DEFAULT FALSE,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    FOREIGN KEY (tenant_id, session_id)
        REFERENCES chat_sessions (tenant_id, session_id)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_chat_sessions_tenant ON chat_sessions (tenant_id);
CREATE INDEX IF NOT EXISTS idx_chat_messages_lookup
    ON chat_messages (tenant_id, session_id, seq_index ASC);

ALTER TABLE chat_sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE chat_sessions FORCE ROW LEVEL SECURITY;
ALTER TABLE chat_messages ENABLE ROW LEVEL SECURITY;
ALTER TABLE chat_messages FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS chat_sessions_tenant_isolation ON chat_sessions;
CREATE POLICY chat_sessions_tenant_isolation ON chat_sessions
    USING (tenant_id = current_setting('app.current_tenant', true));

DROP POLICY IF EXISTS chat_messages_tenant_isolation ON chat_messages;
CREATE POLICY chat_messages_tenant_isolation ON chat_messages
    USING (tenant_id = current_setting('app.current_tenant', true));
""".strip()


def _normalize_dsn(dsn: str) -> str:
    if dsn.startswith("postgresql+psycopg://"):
        return "postgresql://" + dsn.removeprefix("postgresql+psycopg://")
    return dsn


def _parse_metadata(raw_meta: Any) -> dict[str, Any]:
    if isinstance(raw_meta, dict):
        return dict(raw_meta)
    if isinstance(raw_meta, str):
        try:
            parsed = json.loads(raw_meta)
            return parsed if isinstance(parsed, dict) else {}
        except (json.JSONDecodeError, TypeError, ValueError):
            return {}
    return {}


def _normalize_role(value: Any) -> Literal["system", "user", "assistant", "tool"]:
    text = str(value).strip().lower()
    if text in {"system", "user", "assistant", "tool"}:
        return text  # type: ignore[return-value]
    return "user"


class PostgresSessionStore:
    """PostgreSQL session and message store enforcing tenant_id isolation."""

    def __init__(
        self,
        *,
        connection: Any = None,
        connection_pool: Any = None,
        connection_factory: Callable[[], Any] | None = None,
        connection_string: str | None = None,
        enforce_tenant_filter: bool = True,
    ) -> None:
        self._connection = connection
        self._connection_pool = connection_pool
        self._connection_factory = connection_factory
        self._connection_string = (
            _normalize_dsn(connection_string)
            if connection_string is not None
            else (
                _normalize_dsn(get_settings().database_url)
                if connection is None and connection_pool is None and connection_factory is None
                else None
            )
        )
        self.enforce_tenant_filter = enforce_tenant_filter

    @staticmethod
    def _validate_keys(tenant_id: str, session_id: str) -> tuple[str, str]:
        clean_tenant = tenant_id.strip() if isinstance(tenant_id, str) else ""
        if not clean_tenant:
            raise TenantIsolationError("tenant_id is required and cannot be empty.")
        clean_session = session_id.strip() if isinstance(session_id, str) else ""
        if not clean_session:
            raise MemoryValidationError("session_id is required and cannot be empty.")
        return clean_tenant, clean_session

    @asynccontextmanager
    async def _get_connection(self) -> AsyncIterator[Any]:
        if self._connection_pool is not None:
            async with self._connection_pool.connection() as conn:
                yield conn
            return

        if self._connection_factory is not None:
            conn = self._connection_factory()
            if hasattr(conn, "__aenter__"):
                async with conn as ctx_conn:
                    yield ctx_conn
            elif inspect.iscoroutine(conn):
                awaited_conn = await conn
                yield awaited_conn
            else:
                yield conn
            return

        if self._connection is not None:
            yield self._connection
            return

        if self._connection_string is not None:
            import psycopg

            async with await psycopg.AsyncConnection.connect(self._connection_string) as conn:
                yield conn
            return

        raise MemoryError("No PostgreSQL connection source configured.")

    async def _commit_if_supported(self, conn: Any) -> None:
        if hasattr(conn, "commit"):
            res = conn.commit()
            if inspect.iscoroutine(res):
                await res

    async def _set_tenant_context(self, cur: Any, tenant_id: str) -> None:
        if self.enforce_tenant_filter:
            if not re.fullmatch(r"[a-zA-Z0-9_-]+", tenant_id):
                raise TenantIsolationError("Invalid tenant_id format.")
            await cur.execute(f"SET LOCAL app.current_tenant = '{tenant_id}'")

    def _handle_db_error(self, err: Exception, operation: str) -> NoReturn:
        if isinstance(err, (ValueError, TenantIsolationError, MemoryValidationError, MemoryError)):
            raise err
        raise MemoryError(f"PostgreSQL session {operation} failed: {err}") from err

    async def initialize_schema(self) -> None:
        """Create chat_sessions, chat_messages, indexes, and RLS policies."""
        try:
            async with self._get_connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(SESSION_SCHEMA_SQL)
                await self._commit_if_supported(conn)
        except Exception as err:
            self._handle_db_error(err, "initialize_schema")

    async def _load_state_with_cursor(
        self,
        cur: Any,
        clean_tenant: str,
        clean_session: str,
    ) -> SessionState:
        if self.enforce_tenant_filter:
            sess_sql = """
                SELECT summary, summary_tokens, compacted_count, updated_at
                FROM chat_sessions
                WHERE tenant_id = %s AND session_id = %s
            """
            await cur.execute(sess_sql, (clean_tenant, clean_session))
        else:
            sess_sql = """
                SELECT summary, summary_tokens, compacted_count, updated_at
                FROM chat_sessions
                WHERE session_id = %s
            """
            await cur.execute(sess_sql, (clean_session,))
        sess_row = await cur.fetchone()

        if self.enforce_tenant_filter:
            msg_sql = """
                SELECT id, tenant_id, session_id, role, content, token_count, pinned, metadata, created_at
                FROM chat_messages
                WHERE tenant_id = %s AND session_id = %s
                ORDER BY seq_index ASC, created_at ASC
            """
            await cur.execute(msg_sql, (clean_tenant, clean_session))
        else:
            msg_sql = """
                SELECT id, tenant_id, session_id, role, content, token_count, pinned, metadata, created_at
                FROM chat_messages
                WHERE session_id = %s
                ORDER BY seq_index ASC, created_at ASC
            """
            await cur.execute(msg_sql, (clean_session,))
        msg_rows = await cur.fetchall()

        messages: list[MemoryMessage] = []
        for row in msg_rows:
            created = row[8] if isinstance(row[8], datetime) else datetime.now(UTC)
            msg_id = str(row[0]) if row[0] is not None else uuid4().hex
            row_tenant = str(row[1]) if row[1] is not None else clean_tenant
            row_session = str(row[2]) if row[2] is not None else clean_session
            messages.append(
                MemoryMessage(
                    id=msg_id,
                    tenant_id=row_tenant,
                    session_id=row_session,
                    role=_normalize_role(row[3]),
                    content=str(row[4]),
                    token_count=int(row[5] or 0),
                    pinned=bool(row[6]),
                    metadata=_parse_metadata(row[7]),
                    created_at=created,
                )
            )

        summary = str(sess_row[0]) if sess_row and sess_row[0] is not None else ""
        summary_tokens = int(sess_row[1] or 0) if sess_row else 0
        compacted_count = int(sess_row[2] or 0) if sess_row else 0
        updated_at = (
            sess_row[3] if (sess_row and isinstance(sess_row[3], datetime)) else datetime.now(UTC)
        )
        return SessionState(
            tenant_id=clean_tenant,
            session_id=clean_session,
            summary=summary,
            summary_tokens=summary_tokens,
            messages=messages,
            total_tokens=sum(m.token_count for m in messages) + summary_tokens,
            compacted_count=compacted_count,
            updated_at=updated_at,
        )

    async def get_session_state(self, tenant_id: str, session_id: str) -> SessionState:
        """Load session summary and active messages scoped by tenant_id."""
        clean_tenant, clean_session = self._validate_keys(tenant_id, session_id)
        try:
            async with self._get_connection() as conn, conn.cursor() as cur:
                await self._set_tenant_context(cur, clean_tenant)
                return await self._load_state_with_cursor(cur, clean_tenant, clean_session)
        except Exception as err:
            self._handle_db_error(err, "get_session_state")

    async def append_messages(
        self,
        tenant_id: str,
        session_id: str,
        messages: list[MemoryMessage],
    ) -> SessionState:
        """Append messages into PostgreSQL within a tenant-scoped transaction."""
        clean_tenant, clean_session = self._validate_keys(tenant_id, session_id)
        upsert_session_sql = """
            INSERT INTO chat_sessions (tenant_id, session_id, updated_at)
            VALUES (%s, %s, NOW())
            ON CONFLICT (tenant_id, session_id) DO UPDATE SET updated_at = NOW()
        """
        lock_session_sql = "SELECT tenant_id FROM chat_sessions WHERE tenant_id = %s AND session_id = %s FOR UPDATE"
        max_seq_sql = (
            "SELECT COALESCE(MAX(seq_index), -1) FROM chat_messages "
            "WHERE tenant_id = %s AND session_id = %s"
        )
        insert_msg_sql = """
            INSERT INTO chat_messages (
                id, tenant_id, session_id, seq_index,
                role, content, token_count, pinned, metadata, created_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s)
        """
        update_tokens_sql = (
            "UPDATE chat_sessions SET total_tokens = %s, updated_at = NOW() "
            "WHERE tenant_id = %s AND session_id = %s"
        )
        try:
            async with self._get_connection() as conn:
                async with conn.cursor() as cur:
                    await self._set_tenant_context(cur, clean_tenant)
                    await cur.execute(upsert_session_sql, (clean_tenant, clean_session))
                    await cur.execute(lock_session_sql, (clean_tenant, clean_session))
                    if messages:
                        await cur.execute(max_seq_sql, (clean_tenant, clean_session))
                        row = await cur.fetchone()
                        next_seq = (int(row[0]) if row and row[0] is not None else -1) + 1
                        rows = [
                            (
                                msg.id,
                                clean_tenant,
                                clean_session,
                                next_seq + offset,
                                msg.role,
                                msg.content,
                                msg.token_count,
                                msg.pinned,
                                json.dumps(msg.metadata),
                                msg.created_at,
                            )
                            for offset, msg in enumerate(messages)
                        ]
                        await cur.executemany(insert_msg_sql, rows)
                    state = await self._load_state_with_cursor(cur, clean_tenant, clean_session)
                    await cur.execute(
                        update_tokens_sql,
                        (state.total_tokens, clean_tenant, clean_session),
                    )
                await self._commit_if_supported(conn)
            return state
        except Exception as err:
            self._handle_db_error(err, "append_messages")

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
        """Atomically update session summary and prune only compacted messages."""
        clean_tenant, clean_session = self._validate_keys(tenant_id, session_id)
        safe_summary_tokens = max(0, int(summary_tokens))
        total_tokens = sum(m.token_count for m in retained_messages) + safe_summary_tokens
        upsert_session_sql = """
            INSERT INTO chat_sessions (
                tenant_id, session_id, summary, summary_tokens, total_tokens, compacted_count, updated_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, NOW())
            ON CONFLICT (tenant_id, session_id) DO UPDATE SET
                summary = EXCLUDED.summary,
                summary_tokens = EXCLUDED.summary_tokens,
                total_tokens = EXCLUDED.total_tokens,
                compacted_count = EXCLUDED.compacted_count,
                updated_at = NOW()
        """
        lock_session_sql = "SELECT tenant_id FROM chat_sessions WHERE tenant_id = %s AND session_id = %s FOR UPDATE"
        delete_dropped_sql = (
            "DELETE FROM chat_messages WHERE tenant_id = %s AND session_id = %s AND id = ANY(%s)"
        )
        delete_msgs_sql = "DELETE FROM chat_messages WHERE tenant_id = %s AND session_id = %s"
        update_tokens_sql = (
            "UPDATE chat_sessions SET total_tokens = %s, updated_at = NOW() "
            "WHERE tenant_id = %s AND session_id = %s"
        )
        insert_msg_sql = """
            INSERT INTO chat_messages (
                id, tenant_id, session_id, seq_index,
                role, content, token_count, pinned, metadata, created_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s)
        """
        try:
            async with self._get_connection() as conn:
                async with conn.cursor() as cur:
                    await self._set_tenant_context(cur, clean_tenant)
                    await cur.execute(
                        upsert_session_sql,
                        (
                            clean_tenant,
                            clean_session,
                            summary,
                            safe_summary_tokens,
                            total_tokens,
                            compaction_count,
                        ),
                    )
                    await cur.execute(lock_session_sql, (clean_tenant, clean_session))
                    if dropped_message_ids is not None:
                        dropped_list = [str(mid) for mid in dropped_message_ids if str(mid)]
                        if dropped_list:
                            await cur.execute(
                                delete_dropped_sql, (clean_tenant, clean_session, dropped_list)
                            )
                        state = await self._load_state_with_cursor(cur, clean_tenant, clean_session)
                        await cur.execute(
                            update_tokens_sql,
                            (state.total_tokens, clean_tenant, clean_session),
                        )
                        await self._commit_if_supported(conn)
                        return state

                    await cur.execute(delete_msgs_sql, (clean_tenant, clean_session))
                    if retained_messages:
                        rows = [
                            (
                                msg.id,
                                clean_tenant,
                                clean_session,
                                idx,
                                msg.role,
                                msg.content,
                                msg.token_count,
                                msg.pinned,
                                json.dumps(msg.metadata),
                                msg.created_at,
                            )
                            for idx, msg in enumerate(retained_messages)
                        ]
                        await cur.executemany(insert_msg_sql, rows)
                await self._commit_if_supported(conn)
            return SessionState(
                tenant_id=clean_tenant,
                session_id=clean_session,
                summary=summary,
                summary_tokens=safe_summary_tokens,
                messages=[
                    m.model_copy(
                        update={"tenant_id": clean_tenant, "session_id": clean_session},
                        deep=True,
                    )
                    for m in retained_messages
                ],
                total_tokens=total_tokens,
                compacted_count=compaction_count,
                updated_at=datetime.now(UTC),
            )
        except Exception as err:
            self._handle_db_error(err, "replace_compacted_session")


__all__ = [
    "SESSION_SCHEMA_SQL",
    "PostgresSessionStore",
]
