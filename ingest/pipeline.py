"""Idempotent knowledge base ingestion pipeline into Postgres + pgvector."""

from __future__ import annotations

import logging
from pathlib import Path

from core.config import get_settings
from gateway.embedding import EmbeddingService
from gateway.observability import ObservabilityEvent, get_logger, safe_log
from retrieval.protocol import VectorStoreAdapter

from .chunker import chunk_document
from .models import IngestResult
from .parser import discover_kb_files, parse_document

_logger = get_logger("atlas.ingest.pipeline")


class IngestionPipeline:
    """Discovers, parses, chunks, embeds, and upserts KB documents idempotently."""

    def __init__(
        self,
        store: VectorStoreAdapter,
        embedding_service: EmbeddingService,
        *,
        chunk_size: int | None = None,
        chunk_overlap: int | None = None,
        embedding_batch_size: int | None = None,
    ) -> None:
        settings = get_settings()
        self.store = store
        self.embedding_service = embedding_service
        self.chunk_size = chunk_size if chunk_size is not None else settings.ingest_chunk_size
        self.chunk_overlap = (
            chunk_overlap if chunk_overlap is not None else settings.ingest_chunk_overlap
        )
        self.embedding_batch_size = (
            embedding_batch_size
            if embedding_batch_size is not None
            else settings.ingest_embedding_batch_size
        )

    async def ingest_directory(
        self,
        kb_dir: Path,
        tenant_id: str = "all",
        *,
        force_reindex: bool = False,
    ) -> IngestResult:
        """Ingest all KB files in kb_dir for a tenant or all tenants."""
        files = discover_kb_files(kb_dir, tenant_id)
        result = IngestResult()
        start_cost = float(getattr(self.embedding_service, "total_cost_usd", 0.0) or 0.0)
        start_usage = getattr(self.embedding_service, "total_usage", None)
        start_tokens = (
            int(start_usage.get("total_tokens", 0) or 0) if isinstance(start_usage, dict) else 0
        )

        safe_log(
            _logger,
            logging.INFO,
            "Starting KB ingestion",
            event=ObservabilityEvent.INGEST_START,
            kb_dir=str(kb_dir),
            tenant_id=tenant_id,
            file_count=len(files),
            force_reindex=force_reindex,
        )

        for file_path in files:
            try:
                tenant_hint = None if tenant_id.strip().lower() == "all" else tenant_id.strip()
                doc = parse_document(file_path, tenant_hint=tenant_hint)
                safe_log(
                    _logger,
                    logging.DEBUG,
                    "Parsed KB document",
                    event=ObservabilityEvent.INGEST_DOCUMENT_PARSED,
                    tenant_id=doc.tenant_id,
                    doc_id=doc.doc_id,
                )

                if not force_reindex:
                    existing_hash = await self.store.get_document_hash(doc.tenant_id, doc.doc_id)
                    if existing_hash == doc.content_hash:
                        result.skipped += 1
                        safe_log(
                            _logger,
                            logging.INFO,
                            "Skipping unchanged KB document",
                            event=ObservabilityEvent.INGEST_DOCUMENT_SKIPPED,
                            tenant_id=doc.tenant_id,
                            doc_id=doc.doc_id,
                        )
                        continue

                chunks = chunk_document(
                    doc,
                    chunk_size=self.chunk_size,
                    chunk_overlap=self.chunk_overlap,
                )
                if not chunks:
                    result.warnings.append(f"No chunks produced for {file_path}")
                    continue

                embeddings = await self.embedding_service.embed_documents(
                    [chunk.content for chunk in chunks],
                    batch_size=self.embedding_batch_size,
                )
                embedded_chunks = [
                    chunk.model_copy(update={"embedding": emb})
                    for chunk, emb in zip(chunks, embeddings, strict=True)
                ]

                doc_meta = {
                    "tenant_id": doc.tenant_id,
                    "doc_id": doc.doc_id,
                    "title": doc.title,
                    "doc_type": doc.doc_type,
                    "source_path": doc.source_path,
                    "version": doc.version,
                    "effective_date": doc.effective_date,
                    "status": doc.status,
                    "supersedes": doc.supersedes,
                    "content_hash": doc.content_hash,
                    "metadata": doc.metadata,
                }
                stored_count = await self.store.upsert_document_and_chunks(
                    doc_meta, embedded_chunks
                )
                result.documents_processed += 1
                result.chunks_created += stored_count

                safe_log(
                    _logger,
                    logging.INFO,
                    "Upserted KB document and chunks",
                    event=ObservabilityEvent.INGEST_DOCUMENT_UPSERTED,
                    tenant_id=doc.tenant_id,
                    doc_id=doc.doc_id,
                    chunks=stored_count,
                )
            except Exception as err:
                err_msg = f"{file_path}: {err}"
                result.errors.append(err_msg)
                safe_log(
                    _logger,
                    logging.ERROR,
                    f"Failed to ingest {file_path}: {err}",
                    event=ObservabilityEvent.INGEST_FAILED,
                    file_path=str(file_path),
                )

        end_cost = float(getattr(self.embedding_service, "total_cost_usd", 0.0) or 0.0)
        end_usage = getattr(self.embedding_service, "total_usage", None)
        end_tokens = (
            int(end_usage.get("total_tokens", 0) or 0) if isinstance(end_usage, dict) else 0
        )
        result.cost_usd = round(max(0.0, end_cost - start_cost), 8)
        result.tokens_used = max(0, end_tokens - start_tokens)

        safe_log(
            _logger,
            logging.INFO,
            "KB ingestion finished",
            event=ObservabilityEvent.INGEST_COMPLETE,
            documents_processed=result.documents_processed,
            chunks_created=result.chunks_created,
            skipped=result.skipped,
            tokens_used=result.tokens_used,
            cost_usd=result.cost_usd,
            errors=len(result.errors),
        )
        return result


__all__ = ["IngestionPipeline"]
