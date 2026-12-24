"""PostgreSQL + pgvector storage and tenant-isolated hybrid search adapter."""

from __future__ import annotations

import contextlib
import inspect
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any, Literal, NoReturn

from core.config import get_settings
from gateway.exceptions import (
    IncompatibleEmbeddingError,
    TenantIsolationError,
    VectorStoreError,
)

from .models import DocumentChunk, RetrievalResult

SCHEMA_SQL = """
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS kb_documents (
    tenant_id TEXT NOT NULL,
    doc_id TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    doc_type TEXT NOT NULL DEFAULT '',
    source_path TEXT NOT NULL DEFAULT '',
    version TEXT NOT NULL DEFAULT '',
    effective_date TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    supersedes TEXT,
    content_hash TEXT NOT NULL,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, doc_id)
);

CREATE TABLE IF NOT EXISTS kb_chunks (
    chunk_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    doc_id TEXT NOT NULL,
    source_path TEXT NOT NULL DEFAULT '',
    section TEXT NOT NULL DEFAULT '',
    version TEXT NOT NULL DEFAULT '',
    effective_date TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    doc_type TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL,
    content_hash TEXT NOT NULL DEFAULT '',
    chunk_index INTEGER NOT NULL DEFAULT 0,
    embedding vector(768) NOT NULL,
    tsv tsvector GENERATED ALWAYS AS (
        to_tsvector(
            'english',
            coalesce(title, '') || ' ' || coalesce(section, '') || ' ' || coalesce(content, '')
        )
    ) STORED,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    FOREIGN KEY (tenant_id, doc_id)
        REFERENCES kb_documents (tenant_id, doc_id)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_kb_documents_tenant ON kb_documents (tenant_id);
CREATE INDEX IF NOT EXISTS idx_kb_chunks_tenant ON kb_chunks (tenant_id);
CREATE INDEX IF NOT EXISTS idx_kb_chunks_tenant_status ON kb_chunks (tenant_id, status);
CREATE INDEX IF NOT EXISTS idx_kb_chunks_embedding_hnsw
    ON kb_chunks USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS idx_kb_chunks_tsv_gin ON kb_chunks USING gin (tsv);

ALTER TABLE kb_documents ENABLE ROW LEVEL SECURITY;
ALTER TABLE kb_documents FORCE ROW LEVEL SECURITY;
ALTER TABLE kb_chunks ENABLE ROW LEVEL SECURITY;
ALTER TABLE kb_chunks FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS kb_documents_tenant_isolation ON kb_documents;
CREATE POLICY kb_documents_tenant_isolation ON kb_documents
    USING (tenant_id = current_setting('app.current_tenant', true));

DROP POLICY IF EXISTS kb_chunks_tenant_isolation ON kb_chunks;
CREATE POLICY kb_chunks_tenant_isolation ON kb_chunks
    USING (tenant_id = current_setting('app.current_tenant', true));
""".strip()


def build_schema_sql(dimensions: int = 768) -> str:
    """Return DDL script parameterized for the configured embedding dimensionality."""
    if dimensions <= 0:
        raise ValueError(f"dimensions must be greater than 0, got {dimensions}.")
    if dimensions == 768:
        return SCHEMA_SQL
    return SCHEMA_SQL.replace("vector(768)", f"vector({dimensions})")


def _normalize_dsn(dsn: str) -> str:
    if dsn.startswith("postgresql+psycopg://"):
        return "postgresql://" + dsn.removeprefix("postgresql+psycopg://")
    return dsn


def _to_vector_param(vec: list[float]) -> Any:
    """Wrap float list into pgvector Vector with list-equality support for tests."""
    try:
        from pgvector import Vector

        class _VectorParam(Vector):
            def __eq__(self, other: object) -> bool:
                if isinstance(other, (list, tuple)):
                    return list(self.to_list()) == list(other)
                return bool(super().__eq__(other))

        return _VectorParam(vec)
    except Exception:
        return vec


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


def _normalize_status(value: Any) -> Literal["active", "superseded"]:
    return "superseded" if str(value).strip().lower() == "superseded" else "active"


class PGVectorStoreAdapter:
    """PostgreSQL + pgvector adapter enforcing SQL-level tenant isolation prior to ranking."""

    def __init__(
        self,
        dimensions: int = 768,
        connection: Any = None,
        connection_pool: Any = None,
        connection_factory: Callable[[], Any] | None = None,
        connection_string: str | None = None,
        enforce_tenant_filter: bool = True,
    ) -> None:
        if dimensions <= 0:
            raise ValueError(f"dimensions must be greater than 0, got {dimensions}")
        self._dimensions = dimensions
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

    @property
    def dimensions(self) -> int:
        return self._dimensions

    @staticmethod
    def _validate_tenant_id(tenant_id: str) -> str:
        if not isinstance(tenant_id, str) or not tenant_id.strip():
            raise TenantIsolationError("tenant_id must be a non-empty string.")
        return tenant_id.strip()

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

        raise VectorStoreError("No PostgreSQL connection source configured.", backend="pgvector")

    async def _register_vector_if_needed(self, conn: Any) -> None:
        with contextlib.suppress(Exception):
            from pgvector.psycopg import register_vector_async

            await register_vector_async(conn)

    async def _commit_if_supported(self, conn: Any) -> None:
        if hasattr(conn, "commit"):
            res = conn.commit()
            if inspect.iscoroutine(res):
                await res

    def _handle_db_error(self, err: Exception, operation: str) -> NoReturn:
        if isinstance(
            err,
            (ValueError, TenantIsolationError, IncompatibleEmbeddingError, VectorStoreError),
        ):
            raise err

        err_msg = str(err).lower()
        is_transient = any(
            term in err_msg
            for term in (
                "connection reset",
                "connection refused",
                "connection closed",
                "terminating connection",
                "broken pipe",
                "timeout",
                "temporarily unavailable",
                "deadlock detected",
            )
        ) or isinstance(err, (ConnectionError, TimeoutError))

        raise VectorStoreError(
            f"PostgreSQL/pgvector {operation} failed: {err}",
            backend="pgvector",
            retryable=is_transient,
        ) from err

    async def _set_tenant_context(self, cur: Any, tenant_id: str) -> None:
        if self.enforce_tenant_filter:
            await cur.execute("SELECT set_config('app.current_tenant', %s, true)", (tenant_id,))

    async def initialize_schema(self) -> None:
        """Create vector extension, KB tables, HNSW/GIN indexes, and RLS policies."""
        ddl = build_schema_sql(self._dimensions)
        try:
            async with self._get_connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(ddl)
                await self._commit_if_supported(conn)
        except Exception as err:
            self._handle_db_error(err, "initialize_schema")

    async def get_document_hash(self, tenant_id: str, doc_id: str) -> str | None:
        """Return stored content_hash for (tenant_id, doc_id), or None if not indexed."""
        clean_tenant = self._validate_tenant_id(tenant_id)
        if not doc_id.strip():
            raise ValueError("doc_id must be a non-empty string.")

        sql = "SELECT content_hash FROM kb_documents WHERE tenant_id = %s AND doc_id = %s"
        try:
            async with self._get_connection() as conn, conn.cursor() as cur:
                await self._set_tenant_context(cur, clean_tenant)
                await cur.execute(sql, (clean_tenant, doc_id))
                row = await cur.fetchone()
            return str(row[0]) if row else None
        except Exception as err:
            self._handle_db_error(err, "get_document_hash")

    async def upsert_document_and_chunks(
        self,
        doc_meta: dict[str, Any],
        chunks: list[DocumentChunk],
    ) -> int:
        """Upsert kb_documents record and atomically replace its kb_chunks rows."""
        raw_tenant = doc_meta.get("tenant_id") or doc_meta.get("tenant") or ""
        clean_tenant = self._validate_tenant_id(str(raw_tenant))
        doc_id = str(doc_meta.get("doc_id") or "").strip()
        if not doc_id:
            raise ValueError("doc_meta must contain a non-empty 'doc_id'.")

        for chunk in chunks:
            if chunk.tenant_id != clean_tenant:
                raise TenantIsolationError(
                    f"Chunk '{chunk.chunk_id}' tenant_id '{chunk.tenant_id}' "
                    f"does not match document tenant_id '{clean_tenant}'."
                )
            if chunk.embedding is None:
                raise ValueError(f"Chunk '{chunk.chunk_id}' is missing embedding vector.")
            if len(chunk.embedding) != self._dimensions:
                raise IncompatibleEmbeddingError(
                    requested=len(chunk.embedding),
                    supported=self._dimensions,
                )

        doc_sql = """
            INSERT INTO kb_documents (
                tenant_id, doc_id, title, doc_type, source_path,
                version, effective_date, status, supersedes, content_hash, metadata
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
            ON CONFLICT (tenant_id, doc_id) DO UPDATE SET
                title = EXCLUDED.title,
                doc_type = EXCLUDED.doc_type,
                source_path = EXCLUDED.source_path,
                version = EXCLUDED.version,
                effective_date = EXCLUDED.effective_date,
                status = EXCLUDED.status,
                supersedes = EXCLUDED.supersedes,
                content_hash = EXCLUDED.content_hash,
                metadata = EXCLUDED.metadata,
                updated_at = NOW()
        """
        doc_params = (
            clean_tenant,
            doc_id,
            str(doc_meta.get("title") or ""),
            str(doc_meta.get("doc_type") or ""),
            str(doc_meta.get("source_path") or ""),
            str(doc_meta.get("version") or ""),
            str(doc_meta.get("effective_date") or ""),
            _normalize_status(doc_meta.get("status", "active")),
            doc_meta.get("supersedes"),
            str(doc_meta.get("content_hash") or ""),
            json.dumps(doc_meta.get("metadata") or {}),
        )

        delete_chunks_sql = "DELETE FROM kb_chunks WHERE tenant_id = %s AND doc_id = %s"
        insert_chunk_sql = """
            INSERT INTO kb_chunks (
                chunk_id, tenant_id, doc_id, source_path, section,
                version, effective_date, status, doc_type, title,
                content, content_hash, chunk_index, embedding, metadata
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
            ON CONFLICT (chunk_id) DO UPDATE SET
                tenant_id = EXCLUDED.tenant_id,
                doc_id = EXCLUDED.doc_id,
                source_path = EXCLUDED.source_path,
                section = EXCLUDED.section,
                version = EXCLUDED.version,
                effective_date = EXCLUDED.effective_date,
                status = EXCLUDED.status,
                doc_type = EXCLUDED.doc_type,
                title = EXCLUDED.title,
                content = EXCLUDED.content,
                content_hash = EXCLUDED.content_hash,
                chunk_index = EXCLUDED.chunk_index,
                embedding = EXCLUDED.embedding,
                metadata = EXCLUDED.metadata
        """

        chunk_rows: list[tuple[Any, ...]] = []
        for chunk in chunks:
            assert chunk.embedding is not None
            chunk_rows.append(
                (
                    chunk.chunk_id,
                    clean_tenant,
                    chunk.doc_id,
                    chunk.source_path,
                    chunk.section,
                    chunk.version,
                    chunk.effective_date,
                    chunk.status,
                    chunk.doc_type,
                    chunk.title,
                    chunk.content,
                    chunk.content_hash,
                    chunk.chunk_index,
                    _to_vector_param(chunk.embedding),
                    json.dumps(chunk.metadata),
                )
            )

        try:
            async with self._get_connection() as conn:
                await self._register_vector_if_needed(conn)
                async with conn.cursor() as cur:
                    await self._set_tenant_context(cur, clean_tenant)
                    await cur.execute(doc_sql, doc_params)
                    await cur.execute(delete_chunks_sql, (clean_tenant, doc_id))
                    if chunk_rows:
                        await cur.executemany(insert_chunk_sql, chunk_rows)
                await self._commit_if_supported(conn)
            return len(chunk_rows)
        except Exception as err:
            self._handle_db_error(err, "upsert_document_and_chunks")

    def _rows_to_results(
        self, rows: list[Any], *, round_score: bool = False
    ) -> list[RetrievalResult]:
        results: list[RetrievalResult] = []
        for rank, row in enumerate(rows, start=1):
            score = float(row[10])
            results.append(
                RetrievalResult(
                    chunk_id=str(row[0]),
                    doc_id=str(row[1]),
                    tenant_id=str(row[2]),
                    source_path=str(row[3] or ""),
                    section=str(row[4] or ""),
                    version=str(row[5] or ""),
                    effective_date=str(row[6] or ""),
                    status=_normalize_status(row[7]),
                    content=str(row[8]),
                    metadata=_parse_metadata(row[9]),
                    score=round(score, 6) if round_score else score,
                    rank=rank,
                )
            )
        return results

    async def search_vector(
        self,
        tenant_id: str,
        query_vector: list[float],
        top_k: int = 5,
        *,
        include_superseded: bool = False,
        doc_type: str | None = None,
    ) -> list[RetrievalResult]:
        """Search pgvector using cosine similarity with pre-ranking SQL tenant filtering."""
        clean_tenant = self._validate_tenant_id(tenant_id)
        if len(query_vector) != self._dimensions:
            raise IncompatibleEmbeddingError(
                requested=len(query_vector),
                supported=self._dimensions,
            )
        if top_k <= 0:
            return []

        vec = _to_vector_param(query_vector)
        where_clauses: list[str] = []
        params: list[Any] = [vec]

        if self.enforce_tenant_filter:
            where_clauses.append("tenant_id = %s")
            params.append(clean_tenant)

        if not include_superseded:
            where_clauses.append("status = %s")
            params.append("active")

        if doc_type is not None:
            where_clauses.append("doc_type = %s")
            params.append(doc_type)

        where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
        params.extend([vec, top_k])

        sql = f"""
            SELECT
                chunk_id,
                doc_id,
                tenant_id,
                source_path,
                section,
                version,
                effective_date,
                status,
                content,
                metadata,
                1 - (embedding <=> %s) AS similarity_score
            FROM kb_chunks
            {where_sql}
            ORDER BY embedding <=> %s ASC
            LIMIT %s
        """

        try:
            async with self._get_connection() as conn:
                await self._register_vector_if_needed(conn)
                async with conn.cursor() as cur:
                    await self._set_tenant_context(cur, clean_tenant)
                    await cur.execute(sql, tuple(params))
                    rows = await cur.fetchall()
            return self._rows_to_results(rows, round_score=False)
        except Exception as err:
            self._handle_db_error(err, "search_vector")

    async def search_keyword(
        self,
        tenant_id: str,
        query: str,
        top_k: int = 5,
        *,
        include_superseded: bool = False,
        doc_type: str | None = None,
    ) -> list[RetrievalResult]:
        """Search Postgres tsvector index using websearch_to_tsquery with OR-token fallback."""
        clean_tenant = self._validate_tenant_id(tenant_id)
        if top_k <= 0 or not query.strip():
            return []

        def _build_query_and_params(tsquery_expr: str) -> tuple[str, tuple[Any, ...]]:
            where_clauses: list[str] = []
            params: list[Any] = [query]

            if self.enforce_tenant_filter:
                where_clauses.append("tenant_id = %s")
                params.append(clean_tenant)

            if not include_superseded:
                where_clauses.append("status = %s")
                params.append("active")

            if doc_type is not None:
                where_clauses.append("doc_type = %s")
                params.append(doc_type)

            where_clauses.append(f"tsv @@ {tsquery_expr}")
            params.append(query)
            params.append(top_k)
            where_sql = f"WHERE {' AND '.join(where_clauses)}"
            sql = f"""
                SELECT
                    chunk_id,
                    doc_id,
                    tenant_id,
                    source_path,
                    section,
                    version,
                    effective_date,
                    status,
                    content,
                    metadata,
                    ts_rank_cd(tsv, {tsquery_expr}) AS keyword_score
                FROM kb_chunks
                {where_sql}
                ORDER BY keyword_score DESC
                LIMIT %s
            """
            return sql, tuple(params)

        strict_sql, strict_params = _build_query_and_params("websearch_to_tsquery('english', %s)")
        or_sql, or_params = _build_query_and_params(
            "replace(plainto_tsquery('english', %s)::text, ' & ', ' | ')::tsquery"
        )

        try:
            async with self._get_connection() as conn, conn.cursor() as cur:
                await self._set_tenant_context(cur, clean_tenant)
                await cur.execute(strict_sql, strict_params)
                rows = await cur.fetchall()
                if not rows:
                    await cur.execute(or_sql, or_params)
                    rows = await cur.fetchall()
            return self._rows_to_results(rows, round_score=True)
        except Exception as err:
            self._handle_db_error(err, "search_keyword")


__all__ = [
    "SCHEMA_SQL",
    "PGVectorStoreAdapter",
    "build_schema_sql",
]
