"""Command-line entrypoint for ingesting Atlas knowledge base documents."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from core.config import get_settings
from core.db import extract_role_from_dsn, grant_runtime_role_privileges
from gateway.embedding import EmbeddingService
from gateway.observability import configure_logging
from retrieval.pgvector_store import PGVectorStoreAdapter

from .pipeline import IngestionPipeline


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Ingest Atlas KB Markdown and PDF documents into Postgres + pgvector."
    )
    parser.add_argument(
        "--path",
        type=Path,
        default=Path("kb"),
        help="Path to the root KB directory (default: kb).",
    )
    parser.add_argument(
        "--tenant",
        type=str,
        default="all",
        help="Tenant slug to ingest or 'all' (default: all).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Force re-indexing even when document content hashes match.",
    )
    parser.add_argument(
        "--log-level",
        type=str,
        default=None,
        help="Logging verbosity for `atlas` logger (defaults to LOG_LEVEL env, e.g. INFO, DEBUG).",
    )
    parser.add_argument(
        "--log-file",
        type=Path,
        default=None,
        help="Optional path to also write structured JSON ingestion logs.",
    )
    return parser


async def _run_ingest(kb_dir: Path, tenant_id: str, force: bool) -> int:
    settings = get_settings()
    admin_dsn = settings.admin_psycopg_dsn()
    runtime_dsn = settings.psycopg_dsn()

    if admin_dsn != runtime_dsn:
        admin_store = PGVectorStoreAdapter(
            dimensions=settings.embedding_dimensions,
            connection_string=admin_dsn,
        )
        await admin_store.initialize_schema()
        await grant_runtime_role_privileges(admin_dsn, extract_role_from_dsn(runtime_dsn))
        store = PGVectorStoreAdapter(
            dimensions=settings.embedding_dimensions,
            connection_string=settings.database_url,
        )
    else:
        store = PGVectorStoreAdapter(
            dimensions=settings.embedding_dimensions,
            connection_string=settings.database_url,
        )
        await store.initialize_schema()

    embedding_service = EmbeddingService()
    pipeline = IngestionPipeline(store=store, embedding_service=embedding_service)
    result = await pipeline.ingest_directory(
        kb_dir=kb_dir,
        tenant_id=tenant_id,
        force_reindex=force,
    )
    print(json.dumps(result.model_dump(), indent=2))
    return 1 if result.errors else 0


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for `python -m ingest.cli`."""
    parser = _build_arg_parser()
    args = parser.parse_args(argv)
    effective_level = str(args.log_level or get_settings().log_level)
    configure_logging(level=effective_level, log_file=args.log_file)
    return asyncio.run(_run_ingest(args.path, args.tenant, args.force))


if __name__ == "__main__":
    raise SystemExit(main())
