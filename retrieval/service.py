"""Tenant-isolated hybrid retrieval orchestration with graceful degradation."""

from __future__ import annotations

import asyncio
import logging
import time

from core.config import get_settings
from gateway.embedding import EmbeddingService
from gateway.exceptions import (
    EmbeddingError,
    IncompatibleEmbeddingError,
    RetrievalError,
    TenantIsolationError,
)
from gateway.observability import ObservabilityEvent, get_logger, safe_log

from .fusion import reciprocal_rank_fusion
from .models import RetrievalQuery, RetrievalResponse, RetrievalResult
from .protocol import RerankerProtocol, VectorStoreAdapter
from .sanitizer import sanitize_chunk_text

_logger = get_logger("atlas.retrieval.service")


class RetrievalService:
    """Orchestrates tenant-validated hybrid search, RRF fusion, reranking, and sanitization."""

    def __init__(
        self,
        store: VectorStoreAdapter,
        embedding_service: EmbeddingService | None = None,
        reranker: RerankerProtocol | None = None,
        enable_reranking: bool | None = None,
    ) -> None:
        settings = get_settings()
        self.store = store
        self.embedding_service = embedding_service
        self.reranker = reranker
        self.enable_reranking = (
            enable_reranking if enable_reranking is not None else settings.enable_reranking
        )

        if (
            self.embedding_service is not None
            and self.embedding_service.dimensions != self.store.dimensions
        ):
            raise IncompatibleEmbeddingError(
                requested=self.embedding_service.dimensions,
                supported=self.store.dimensions,
            )

    async def search(self, query: RetrievalQuery) -> RetrievalResponse:
        """Execute dense, sparse, or hybrid tenant-scoped search with optional reranking."""
        start_time = time.perf_counter()

        clean_tenant = query.tenant_id.strip() if isinstance(query.tenant_id, str) else ""
        if not clean_tenant:
            raise TenantIsolationError("tenant_id is required and cannot be empty.")

        should_rerank = bool(query.rerank and self.enable_reranking and self.reranker is not None)
        final_top_k = query.rerank_top_k or query.top_k
        if should_rerank:
            candidate_top_k = max(query.top_k * 3, 20, final_top_k * 2)
        elif query.search_mode == "hybrid":
            candidate_top_k = query.top_k * 2
        else:
            candidate_top_k = query.top_k

        safe_log(
            _logger,
            logging.INFO,
            "Starting tenant-scoped retrieval",
            event=ObservabilityEvent.RETRIEVAL_START,
            tenant_id=clean_tenant,
            search_mode=query.search_mode,
            top_k=query.top_k,
            should_rerank=should_rerank,
        )

        degraded_to_sparse = False
        effective_search_mode = query.search_mode
        results: list[RetrievalResult] = []
        embedding_cost_usd = 0.0
        embedding_prompt_tokens = 0

        if query.search_mode == "sparse":
            results = await self.store.search_keyword(
                tenant_id=clean_tenant,
                query=query.query,
                top_k=candidate_top_k,
                include_superseded=query.include_superseded,
                doc_type=query.doc_type,
            )
        else:
            query_vector: list[float] | None = None
            if self.embedding_service is None:
                if query.search_mode == "dense":
                    raise RetrievalError(
                        "Search mode 'dense' requires an EmbeddingService, but none was provided."
                    )
                # Hybrid mode degrades gracefully to sparse keyword search when no embedder is configured
                degraded_to_sparse = True
                effective_search_mode = "sparse"
                safe_log(
                    _logger,
                    logging.WARNING,
                    "No EmbeddingService configured; degrading hybrid search to sparse keyword search",
                    event=ObservabilityEvent.RETRIEVAL_DEGRADED_SPARSE,
                    tenant_id=clean_tenant,
                    requested_search_mode=query.search_mode,
                    search_mode=effective_search_mode,
                )
            else:
                try:
                    if hasattr(self.embedding_service, "embed_query_with_usage"):
                        (
                            query_vector,
                            embedding_cost_usd,
                            embedding_prompt_tokens,
                        ) = await self.embedding_service.embed_query_with_usage(query.query)
                    else:
                        query_vector = await self.embedding_service.embed_query(query.query)
                except (EmbeddingError, TimeoutError, ConnectionError) as err:
                    degraded_to_sparse = True
                    effective_search_mode = "sparse"
                    safe_log(
                        _logger,
                        logging.WARNING,
                        f"Embedding failed during retrieval; degrading to sparse keyword search: {err}",
                        event=ObservabilityEvent.RETRIEVAL_DEGRADED_SPARSE,
                        tenant_id=clean_tenant,
                        requested_search_mode=query.search_mode,
                        search_mode=effective_search_mode,
                    )

            if degraded_to_sparse or query_vector is None:
                results = await self.store.search_keyword(
                    tenant_id=clean_tenant,
                    query=query.query,
                    top_k=candidate_top_k,
                    include_superseded=query.include_superseded,
                    doc_type=query.doc_type,
                )
            elif query.search_mode == "dense":
                results = await self.store.search_vector(
                    tenant_id=clean_tenant,
                    query_vector=query_vector,
                    top_k=candidate_top_k,
                    include_superseded=query.include_superseded,
                    doc_type=query.doc_type,
                )
            else:
                vector_task = self.store.search_vector(
                    tenant_id=clean_tenant,
                    query_vector=query_vector,
                    top_k=candidate_top_k,
                    include_superseded=query.include_superseded,
                    doc_type=query.doc_type,
                )
                keyword_task = self.store.search_keyword(
                    tenant_id=clean_tenant,
                    query=query.query,
                    top_k=candidate_top_k,
                    include_superseded=query.include_superseded,
                    doc_type=query.doc_type,
                )
                vector_results, keyword_results = await asyncio.gather(vector_task, keyword_task)
                results = reciprocal_rank_fusion(
                    vector_results=vector_results,
                    keyword_results=keyword_results,
                    top_k=candidate_top_k,
                )

        reranked = False
        if should_rerank and results and self.reranker is not None:
            try:
                safe_log(
                    _logger,
                    logging.INFO,
                    "Reranking retrieval candidates",
                    event=ObservabilityEvent.RETRIEVAL_RERANK_START,
                    tenant_id=clean_tenant,
                    candidate_count=len(results),
                    top_k=final_top_k,
                )
                results = await self.reranker.rerank(query.query, results, top_k=final_top_k)
                reranked = True
                safe_log(
                    _logger,
                    logging.INFO,
                    "Reranking completed",
                    event=ObservabilityEvent.RETRIEVAL_RERANK_SUCCESS,
                    tenant_id=clean_tenant,
                    final_count=len(results),
                )
            except Exception as err:
                safe_log(
                    _logger,
                    logging.WARNING,
                    f"Reranking failed; falling back to pre-rerank results: {err}",
                    event=ObservabilityEvent.RETRIEVAL_RERANK_FAILED,
                    tenant_id=clean_tenant,
                )
                results = results[:final_top_k]
        else:
            results = results[:final_top_k]

        if query.sanitize and results:
            sanitized_results: list[RetrievalResult] = []
            for rank, item in enumerate(results, start=1):
                clean_text, detected = sanitize_chunk_text(item.content)
                if detected:
                    safe_log(
                        _logger,
                        logging.WARNING,
                        "Prompt injection pattern neutralized in retrieved chunk",
                        event=ObservabilityEvent.RETRIEVAL_INJECTION_DETECTED,
                        tenant_id=clean_tenant,
                        chunk_id=item.chunk_id,
                        doc_id=item.doc_id,
                    )
                sanitized_results.append(
                    item.model_copy(
                        update={
                            "content": clean_text,
                            "injection_detected": detected,
                            "rank": rank,
                        }
                    )
                )
            results = sanitized_results
        else:
            results = [
                item.model_copy(update={"rank": rank}) for rank, item in enumerate(results, start=1)
            ]

        latency_ms = round((time.perf_counter() - start_time) * 1000, 2)
        safe_log(
            _logger,
            logging.INFO,
            "Retrieval completed",
            event=ObservabilityEvent.RETRIEVAL_SUCCESS,
            tenant_id=clean_tenant,
            requested_search_mode=query.search_mode,
            search_mode=effective_search_mode,
            total_results=len(results),
            reranked=reranked,
            degraded_to_sparse=degraded_to_sparse,
            latency_ms=latency_ms,
            embedding_cost_usd=embedding_cost_usd,
            embedding_prompt_tokens=embedding_prompt_tokens,
        )

        return RetrievalResponse(
            tenant_id=clean_tenant,
            query=query.query,
            results=results,
            total_results=len(results),
            search_mode=effective_search_mode,
            reranked=reranked,
            degraded_to_sparse=degraded_to_sparse,
            latency_ms=latency_ms,
            embedding_cost_usd=embedding_cost_usd,
            embedding_prompt_tokens=embedding_prompt_tokens,
        )


__all__ = ["RetrievalService"]
