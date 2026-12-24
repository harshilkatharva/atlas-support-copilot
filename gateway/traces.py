"""Correlated request trace models, tenant-scoped stores, and JSONL export helpers."""

from __future__ import annotations

import asyncio
import inspect
import json
import re
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, NoReturn, Protocol, runtime_checkable

from pydantic import BaseModel, Field, model_validator

from core.config import get_settings
from gateway.exceptions import AtlasError, TenantIsolationError

TRACE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS request_traces (
    id BIGSERIAL PRIMARY KEY,
    request_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'rag',
    model TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL DEFAULT '',
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    latency_ms DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    cost_usd DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    fallback_used BOOLEAN NOT NULL DEFAULT FALSE,
    guardrail_triggered BOOLEAN NOT NULL DEFAULT FALSE,
    status TEXT NOT NULL DEFAULT 'completed',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_request_traces_tenant_created
    ON request_traces (tenant_id, created_at DESC);

ALTER TABLE request_traces ENABLE ROW LEVEL SECURITY;
ALTER TABLE request_traces FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS request_traces_tenant_isolation ON request_traces;
CREATE POLICY request_traces_tenant_isolation ON request_traces
    USING (tenant_id = current_setting('app.current_tenant', true));
"""


def _normalize_dsn(dsn: str) -> str:
    if dsn.startswith("postgresql+psycopg://"):
        return "postgresql://" + dsn.removeprefix("postgresql+psycopg://")
    return dsn


class RequestTraceRecord(BaseModel):
    """Single correlated execution trace persisted per `/chat` request."""

    request_id: str
    tenant_id: str
    session_id: str = "default"
    mode: Literal["rag", "agent", "ingest"] = "rag"
    model: str = ""
    provider: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int | None = None
    latency_ms: float = 0.0
    cost_usd: float = 0.0
    fallback_used: bool = False
    guardrail_triggered: bool = False
    status: str = "completed"
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @model_validator(mode="after")
    def _populate_total_tokens(self) -> RequestTraceRecord:
        if self.total_tokens is None:
            self.total_tokens = max(0, self.prompt_tokens) + max(0, self.completion_tokens)
        return self


@runtime_checkable
class TraceStoreProtocol(Protocol):
    """Abstract store contract for tenant-scoped request observability traces."""

    async def record(self, trace: RequestTraceRecord) -> None:
        """Persist a correlated request trace scoped by `trace.tenant_id`."""
        ...

    async def list_traces(self, tenant_id: str, *, limit: int = 50) -> list[RequestTraceRecord]:
        """Return recent traces belonging strictly to `tenant_id`."""
        ...


class InMemoryTraceStore:
    """In-memory `TraceStoreProtocol` backend enforcing tenant filtering."""

    def __init__(self, *, export_path: str | Path | None = None) -> None:
        self._records: dict[str, list[RequestTraceRecord]] = {}
        self._lock = asyncio.Lock()
        self._export_path = Path(export_path) if export_path else None

    @staticmethod
    def _clean_tenant(tenant_id: str) -> str:
        clean = tenant_id.strip() if isinstance(tenant_id, str) else ""
        if not clean:
            raise TenantIsolationError("tenant_id is required for trace access.")
        return clean

    async def record(self, trace: RequestTraceRecord) -> None:
        tenant = self._clean_tenant(trace.tenant_id)
        stored = trace.model_copy(deep=True, update={"tenant_id": tenant})
        async with self._lock:
            self._records.setdefault(tenant, []).append(stored)
            if self._export_path is not None:
                self._export_path.parent.mkdir(parents=True, exist_ok=True)
                with self._export_path.open("a", encoding="utf-8") as handle:
                    handle.write(stored.model_dump_json() + "\n")

    async def list_traces(self, tenant_id: str, *, limit: int = 50) -> list[RequestTraceRecord]:
        tenant = self._clean_tenant(tenant_id)
        safe_limit = max(1, int(limit))
        async with self._lock:
            items = list(self._records.get(tenant, []))
        items.reverse()
        return [item.model_copy(deep=True) for item in items[:safe_limit]]


class PostgresTraceStore:
    """PostgreSQL `TraceStoreProtocol` backend with `request_traces` RLS policies."""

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

        raise AtlasError("No PostgreSQL connection source configured for trace store.")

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
        if isinstance(err, (ValueError, TenantIsolationError, AtlasError)):
            raise err
        raise AtlasError(f"PostgreSQL trace {operation} failed: {err}") from err

    async def initialize_schema(self) -> None:
        """Create `request_traces` table, index, and tenant RLS policy."""
        try:
            async with self._get_connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(TRACE_SCHEMA_SQL)
                await self._commit_if_supported(conn)
        except Exception as err:
            self._handle_db_error(err, "initialize_schema")

    async def record(self, trace: RequestTraceRecord) -> None:
        clean_tenant = trace.tenant_id.strip()
        sql = """
            INSERT INTO request_traces (
                request_id, tenant_id, session_id, mode, model, provider,
                prompt_tokens, completion_tokens, total_tokens, latency_ms,
                cost_usd, fallback_used, guardrail_triggered, status, created_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """
        try:
            async with self._get_connection() as conn:
                async with conn.cursor() as cur:
                    await self._set_tenant_context(cur, clean_tenant)
                    await cur.execute(
                        sql,
                        (
                            trace.request_id,
                            clean_tenant,
                            trace.session_id,
                            trace.mode,
                            trace.model,
                            trace.provider,
                            trace.prompt_tokens,
                            trace.completion_tokens,
                            trace.total_tokens or 0,
                            trace.latency_ms,
                            trace.cost_usd,
                            trace.fallback_used,
                            trace.guardrail_triggered,
                            trace.status,
                            trace.created_at,
                        ),
                    )
                await self._commit_if_supported(conn)
        except Exception as err:
            self._handle_db_error(err, "record")

    async def list_traces(self, tenant_id: str, *, limit: int = 50) -> list[RequestTraceRecord]:
        clean_tenant = tenant_id.strip()
        safe_limit = max(1, int(limit))
        sql = """
            SELECT request_id, tenant_id, session_id, mode, model, provider,
                   prompt_tokens, completion_tokens, total_tokens, latency_ms,
                   cost_usd, fallback_used, guardrail_triggered, status, created_at
            FROM request_traces
            WHERE tenant_id = %s
            ORDER BY created_at DESC, id DESC
            LIMIT %s
        """
        try:
            async with self._get_connection() as conn:
                async with conn.cursor() as cur:
                    await self._set_tenant_context(cur, clean_tenant)
                    await cur.execute(sql, (clean_tenant, safe_limit))
                    rows = await cur.fetchall()
                await self._commit_if_supported(conn)
            result_rows: list[RequestTraceRecord] = []
            for row in rows:
                raw_mode = str(row[3])
                resolved_mode: Literal["rag", "agent", "ingest"] = (
                    "agent"
                    if raw_mode == "agent"
                    else ("ingest" if raw_mode == "ingest" else "rag")
                )
                result_rows.append(
                    RequestTraceRecord(
                        request_id=str(row[0]),
                        tenant_id=str(row[1]),
                        session_id=str(row[2]),
                        mode=resolved_mode,
                        model=str(row[4]),
                        provider=str(row[5]),
                        prompt_tokens=int(row[6] or 0),
                        completion_tokens=int(row[7] or 0),
                        total_tokens=int(row[8] or 0),
                        latency_ms=float(row[9] or 0.0),
                        cost_usd=float(row[10] or 0.0),
                        fallback_used=bool(row[11]),
                        guardrail_triggered=bool(row[12]),
                        status=str(row[13]),
                        created_at=row[14] if isinstance(row[14], datetime) else datetime.now(UTC),
                    )
                )
            return result_rows
        except Exception as err:
            self._handle_db_error(err, "list_traces")


def export_traces_jsonl(traces: Sequence[RequestTraceRecord], path: str | Path) -> int:
    """Write `traces` as newline-delimited JSON to `path` and return line count written."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8") as handle:
        for item in traces:
            handle.write(json.dumps(item.model_dump(mode="json")) + "\n")
    return len(traces)


__all__ = [
    "TRACE_SCHEMA_SQL",
    "InMemoryTraceStore",
    "PostgresTraceStore",
    "RequestTraceRecord",
    "TraceStoreProtocol",
    "export_traces_jsonl",
]
