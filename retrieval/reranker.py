"""Local cross-encoder reranker implementing RerankerProtocol."""

from __future__ import annotations

import asyncio
from typing import Any

from core.config import get_settings

from .models import RetrievalResult


class CrossEncoderReranker:
    """Re-ranks retrieval candidates using a configured sentence-transformers CrossEncoder."""

    def __init__(
        self,
        model_name: str | None = None,
        batch_size: int | None = None,
        max_length: int = 512,
    ) -> None:
        settings = get_settings()
        self.model_name = model_name or settings.reranker_model
        self.batch_size = batch_size or settings.reranker_batch_size
        self.max_length = max_length
        self._model: Any = None

    def _load_model(self) -> Any:
        if self._model is not None:
            return self._model

        from sentence_transformers import CrossEncoder

        self._model = CrossEncoder(self.model_name, max_length=self.max_length)
        return self._model

    def warm_up(self) -> None:
        """Eagerly load the CrossEncoder weights so the first user query stays fast."""
        self._load_model()

    def _predict_sync(self, pairs: list[tuple[str, str]]) -> list[float]:
        model = self._load_model()
        raw_scores = model.predict(
            pairs,
            batch_size=self.batch_size,
            show_progress_bar=False,
        )
        return [float(score) for score in raw_scores]

    async def rerank(
        self,
        query: str,
        results: list[RetrievalResult],
        top_k: int,
    ) -> list[RetrievalResult]:
        """Re-score candidate results against query and return top_k sorted descending."""
        if not results or top_k <= 0:
            return []

        pairs = [(query, result.content) for result in results]
        scores = await asyncio.to_thread(self._predict_sync, pairs)

        scored_candidates: list[tuple[RetrievalResult, float]] = []
        for result, score in zip(results, scores, strict=True):
            updated_meta = dict(result.metadata)
            updated_meta["retrieval_score"] = result.score
            updated_result = result.model_copy(
                update={
                    "score": round(score, 6),
                    "metadata": updated_meta,
                }
            )
            scored_candidates.append((updated_result, score))

        scored_candidates.sort(key=lambda item: item[1], reverse=True)

        final_results: list[RetrievalResult] = []
        for rank, (result, _) in enumerate(scored_candidates[:top_k], start=1):
            final_results.append(result.model_copy(update={"rank": rank}))
        return final_results


__all__ = ["CrossEncoderReranker"]
