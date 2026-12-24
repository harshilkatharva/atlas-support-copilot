"""PostgreSQL approval checkpoint store with atomic UPDATE ... RETURNING and RLS."""

from __future__ import annotations

import inspect
import json
import re
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, Literal, NoReturn

from agent.approvals.models import ApprovalRecord
from core.config import get_settings
from gateway.exceptions import (
    ApprovalConflictError,
    ApprovalError,
    ApprovalNotFoundError,
    TenantIsolationError,
)

APPROVAL_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS approval_requests (
    approval_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    request_id TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    tool_args JSONB NOT NULL,
    idempotency_key TEXT NOT NULL,
    status TEXT NOT NULL,
    reviewer_id TEXT,
    decision_comment TEXT,
    draft_id TEXT,
    agent_state JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    decided_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_approval_requests_tenant_session
    ON approval_requests (tenant_id, session_id, status, created_at DESC);

ALTER TABLE approval_requests ENABLE ROW LEVEL SECURITY;
ALTER TABLE approval_requests FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS approval_requests_tenant_isolation ON approval_requests;
CREATE POLICY approval_requests_tenant_isolation ON approval_requests
    USING (tenant_id = current_setting('app.current_tenant', true));
"""


def _coerce_json_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        loaded = json.loads(raw)
        if isinstance(loaded, dict):
            return loaded
    return {}


def _normalize_dsn(dsn: str) -> str:
    if dsn.startswith("postgresql+psycopg://"):
        return "postgresql://" + dsn.removeprefix("postgresql+psycopg://")
    return dsn


class PostgresApprovalStore:
    """PostgreSQL-backed `ApprovalStoreProtocol` with atomic state-transition claiming."""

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
                get_settings().psycopg_dsn()
                if connection is None and connection_pool is None and connection_factory is None
                else None
            )
        )
        self.enforce_tenant_filter = enforce_tenant_filter

    @asynccontextmanager
    async def _get_connection(self) -> AsyncIterator[Any]:
        if self._connection_pool is not None:
            async with self._connection_pool.connection() as conn:
                yield conn
            return

        if self._connection_factory is not None:
            conn = self._connection_factory()
            if inspect.iscoroutine(conn):
                conn = await conn
            if hasattr(conn, "__aenter__"):
                async with conn as ctx_conn:
                    yield ctx_conn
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

        raise ApprovalError("No PostgreSQL connection source configured for approvals.")

    async def _commit_if_supported(self, conn: Any) -> None:
        if hasattr(conn, "commit"):
            res = conn.commit()
            if inspect.iscoroutine(res):
                await res

    async def _set_tenant_context(self, cur: Any, tenant_id: str) -> None:
        clean = tenant_id.strip()
        if not clean:
            raise TenantIsolationError("tenant_id must be non-empty.")
        if self.enforce_tenant_filter:
            if not re.fullmatch(r"[a-zA-Z0-9_-]+", clean):
                raise TenantIsolationError("Invalid tenant_id format.")
            await cur.execute(f"SET LOCAL app.current_tenant = '{clean}'")

    def _handle_db_error(self, err: Exception, operation: str) -> NoReturn:
        if isinstance(
            err,
            (
                ValueError,
                TenantIsolationError,
                ApprovalNotFoundError,
                ApprovalConflictError,
                ApprovalError,
            ),
        ):
            raise err
        raise ApprovalError(f"PostgreSQL approval {operation} failed: {err}") from err

    @staticmethod
    def _row_to_record(row: tuple[Any, ...]) -> ApprovalRecord:
        return ApprovalRecord(
            approval_id=str(row[0]),
            tenant_id=str(row[1]),
            session_id=str(row[2]),
            request_id=str(row[3]),
            tool_name="draft_refund",
            tool_args=_coerce_json_dict(row[5]),
            idempotency_key=str(row[6]),
            status=row[7],
            reviewer_id=str(row[8]) if row[8] is not None else None,
            decision_comment=str(row[9]) if row[9] is not None else None,
            draft_id=str(row[10]) if row[10] is not None else None,
            agent_state=_coerce_json_dict(row[11]),
            created_at=row[12] if isinstance(row[12], datetime) else datetime.now(UTC),
            decided_at=row[13] if isinstance(row[13], datetime) else None,
        )

    async def initialize_schema(self) -> None:
        """Create `approval_requests` table, index, and tenant RLS policy."""
        try:
            async with self._get_connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(APPROVAL_SCHEMA_SQL)
                await self._commit_if_supported(conn)
        except Exception as err:
            self._handle_db_error(err, "initialize_schema")

    async def create_checkpoint(self, record: ApprovalRecord) -> ApprovalRecord:
        clean_tenant = record.tenant_id.strip()
        sql = """
            INSERT INTO approval_requests (
                approval_id, tenant_id, session_id, request_id, tool_name,
                tool_args, idempotency_key, status, reviewer_id,
                decision_comment, draft_id, agent_state, created_at, decided_at
            )
            VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s, %s::jsonb, %s, %s)
        """
        try:
            async with self._get_connection() as conn:
                async with conn.cursor() as cur:
                    await self._set_tenant_context(cur, clean_tenant)
                    await cur.execute(
                        sql,
                        (
                            record.approval_id,
                            clean_tenant,
                            record.session_id,
                            record.request_id,
                            record.tool_name,
                            json.dumps(record.tool_args),
                            record.idempotency_key,
                            record.status,
                            record.reviewer_id,
                            record.decision_comment,
                            record.draft_id,
                            json.dumps(record.agent_state),
                            record.created_at,
                            record.decided_at,
                        ),
                    )
                await self._commit_if_supported(conn)
            return record.model_copy(deep=True, update={"tenant_id": clean_tenant})
        except Exception as err:
            self._handle_db_error(err, "create_checkpoint")

    async def get_checkpoint(self, tenant_id: str, approval_id: str) -> ApprovalRecord | None:
        clean_tenant = tenant_id.strip()
        sql = """
            SELECT approval_id, tenant_id, session_id, request_id, tool_name,
                   tool_args, idempotency_key, status, reviewer_id,
                   decision_comment, draft_id, agent_state, created_at, decided_at
            FROM approval_requests
            WHERE tenant_id = %s AND approval_id = %s
        """
        try:
            async with self._get_connection() as conn:
                async with conn.cursor() as cur:
                    await self._set_tenant_context(cur, clean_tenant)
                    await cur.execute(sql, (clean_tenant, approval_id))
                    row = await cur.fetchone()
                await self._commit_if_supported(conn)
            return self._row_to_record(row) if row is not None else None
        except Exception as err:
            self._handle_db_error(err, "get_checkpoint")

    async def claim_pending_decision(
        self,
        *,
        tenant_id: str,
        approval_id: str,
        target_status: Literal["executing", "approved", "rejected"],
        reviewer_id: str,
        decision_comment: str,
    ) -> ApprovalRecord:
        clean_tenant = tenant_id.strip()
        now = datetime.now(UTC)
        claim_sql = """
            UPDATE approval_requests
            SET status = %s,
                reviewer_id = %s,
                decision_comment = %s,
                decided_at = %s
            WHERE tenant_id = %s
              AND approval_id = %s
              AND status IN ('pending', 'execution_failed')
            RETURNING approval_id, tenant_id, session_id, request_id, tool_name,
                      tool_args, idempotency_key, status, reviewer_id,
                      decision_comment, draft_id, agent_state, created_at, decided_at
        """
        check_sql = """
            SELECT status FROM approval_requests
            WHERE tenant_id = %s AND approval_id = %s
        """
        try:
            async with self._get_connection() as conn:
                async with conn.cursor() as cur:
                    await self._set_tenant_context(cur, clean_tenant)
                    await cur.execute(
                        claim_sql,
                        (
                            target_status,
                            reviewer_id,
                            decision_comment,
                            now,
                            clean_tenant,
                            approval_id,
                        ),
                    )
                    claimed_row = await cur.fetchone()
                    if claimed_row is not None:
                        await self._commit_if_supported(conn)
                        return self._row_to_record(claimed_row)

                    await cur.execute(check_sql, (clean_tenant, approval_id))
                    existing_row = await cur.fetchone()
                await self._commit_if_supported(conn)

            if existing_row is None:
                raise ApprovalNotFoundError(approval_id)
            raise ApprovalConflictError(approval_id, current_status=str(existing_row[0]))
        except Exception as err:
            self._handle_db_error(err, "claim_pending_decision")

    async def record_execution_result(
        self,
        *,
        tenant_id: str,
        approval_id: str,
        draft_id: str | None,
        status: Literal["approved", "execution_failed", "pending"] = "approved",
    ) -> ApprovalRecord:
        clean_tenant = tenant_id.strip()
        sql = """
            UPDATE approval_requests
            SET draft_id = %s,
                status = %s
            WHERE tenant_id = %s AND approval_id = %s
            RETURNING approval_id, tenant_id, session_id, request_id, tool_name,
                      tool_args, idempotency_key, status, reviewer_id,
                      decision_comment, draft_id, agent_state, created_at, decided_at
        """
        try:
            async with self._get_connection() as conn:
                async with conn.cursor() as cur:
                    await self._set_tenant_context(cur, clean_tenant)
                    await cur.execute(sql, (draft_id, status, clean_tenant, approval_id))
                    row = await cur.fetchone()
                await self._commit_if_supported(conn)
            if row is None:
                raise ApprovalNotFoundError(approval_id)
            return self._row_to_record(row)
        except Exception as err:
            self._handle_db_error(err, "record_execution_result")

    async def list_pending(
        self,
        tenant_id: str,
        *,
        session_id: str | None = None,
    ) -> list[ApprovalRecord]:
        clean_tenant = tenant_id.strip()
        try:
            async with self._get_connection() as conn:
                async with conn.cursor() as cur:
                    await self._set_tenant_context(cur, clean_tenant)
                    if session_id is not None:
                        sql = """
                            SELECT approval_id, tenant_id, session_id, request_id, tool_name,
                                   tool_args, idempotency_key, status, reviewer_id,
                                   decision_comment, draft_id, agent_state, created_at, decided_at
                            FROM approval_requests
                            WHERE tenant_id = %s
                              AND session_id = %s
                              AND status IN ('pending', 'execution_failed')
                            ORDER BY created_at DESC
                        """
                        await cur.execute(sql, (clean_tenant, session_id))
                    else:
                        sql = """
                            SELECT approval_id, tenant_id, session_id, request_id, tool_name,
                                   tool_args, idempotency_key, status, reviewer_id,
                                   decision_comment, draft_id, agent_state, created_at, decided_at
                            FROM approval_requests
                            WHERE tenant_id = %s
                              AND status IN ('pending', 'execution_failed')
                            ORDER BY created_at DESC
                        """
                        await cur.execute(sql, (clean_tenant,))
                    rows = await cur.fetchall()
                await self._commit_if_supported(conn)
            return [self._row_to_record(r) for r in rows]
        except Exception as err:
            self._handle_db_error(err, "list_pending")


__all__ = ["APPROVAL_SCHEMA_SQL", "PostgresApprovalStore"]
