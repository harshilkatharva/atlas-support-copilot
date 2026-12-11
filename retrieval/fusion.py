"""Score normalization, weighted fusion, and Reciprocal Rank Fusion (RRF)."""

from __future__ import annotations

from .models import RetrievalResult


def _clone_with_score(result: RetrievalResult, score: float, rank: int) -> RetrievalResult:
    return result.model_copy(update={"score": score, "rank": rank})


def normalize_min_max(results: list[RetrievalResult]) -> list[RetrievalResult]:
    """Normalize retrieval scores into [0.0, 1.0] via min-max scaling."""
    if not results:
        return []

    scores = [r.score for r in results]
    min_score = min(scores)
    max_score = max(scores)

    if min_score == max_score:
        return [_clone_with_score(r, 1.0, r.rank) for r in results]

    denom = max_score - min_score
    return [_clone_with_score(r, round((r.score - min_score) / denom, 6), r.rank) for r in results]


def weighted_score_fusion(
    vector_results: list[RetrievalResult],
    keyword_results: list[RetrievalResult],
    *,
    vector_weight: float = 0.6,
    keyword_weight: float = 0.4,
    top_k: int = 5,
    score_threshold: float | None = None,
) -> list[RetrievalResult]:
    """Fuse dense and sparse channels using normalized weighted linear combination."""
    if vector_weight < 0 or keyword_weight < 0:
        raise ValueError("vector_weight and keyword_weight must be non-negative.")
    if round(vector_weight + keyword_weight, 4) != 1.0:
        raise ValueError(
            f"vector_weight ({vector_weight}) and keyword_weight ({keyword_weight}) must sum to 1.0."
        )
    if top_k <= 0:
        return []

    norm_vector = normalize_min_max(vector_results)
    norm_keyword = normalize_min_max(keyword_results)

    merged: dict[str, tuple[RetrievalResult, float]] = {}
    for vr in norm_vector:
        merged[vr.chunk_id] = (vr, vr.score * vector_weight)

    for kr in norm_keyword:
        weighted = kr.score * keyword_weight
        if kr.chunk_id in merged:
            prev_result, prev_score = merged[kr.chunk_id]
            merged[kr.chunk_id] = (prev_result, prev_score + weighted)
        else:
            merged[kr.chunk_id] = (kr, weighted)

    candidates: list[tuple[RetrievalResult, float]] = [
        (res, score)
        for res, score in merged.values()
        if score_threshold is None or score >= score_threshold
    ]
    candidates.sort(key=lambda item: item[1], reverse=True)

    return [
        _clone_with_score(result, round(score, 6), rank)
        for rank, (result, score) in enumerate(candidates[:top_k], start=1)
    ]


def reciprocal_rank_fusion(
    vector_results: list[RetrievalResult],
    keyword_results: list[RetrievalResult],
    *,
    k: int = 60,
    top_k: int = 10,
    active_version_boost: float = 1.25,
    superseded_penalty: float = 0.75,
) -> list[RetrievalResult]:
    """Fuse vector and keyword rankings via Reciprocal Rank Fusion with policy-version precedence."""
    if k <= 0:
        raise ValueError("k must be greater than 0.")
    if top_k <= 0:
        return []

    rrf_scores: dict[str, float] = {}
    best_items: dict[str, RetrievalResult] = {}

    for rank, item in enumerate(vector_results, start=1):
        rrf_scores[item.chunk_id] = rrf_scores.get(item.chunk_id, 0.0) + (1.0 / (k + rank))
        best_items.setdefault(item.chunk_id, item)

    for rank, item in enumerate(keyword_results, start=1):
        rrf_scores[item.chunk_id] = rrf_scores.get(item.chunk_id, 0.0) + (1.0 / (k + rank))
        best_items.setdefault(item.chunk_id, item)

    scored: list[tuple[RetrievalResult, float]] = []
    for chunk_id, base_score in rrf_scores.items():
        item = best_items[chunk_id]
        multiplier = active_version_boost if item.status == "active" else superseded_penalty
        scored.append((item, base_score * multiplier))

    scored.sort(
        key=lambda entry: (
            entry[1],
            entry[0].status == "active",
            entry[0].effective_date,
        ),
        reverse=True,
    )

    return [
        _clone_with_score(item, round(score, 6), rank)
        for rank, (item, score) in enumerate(scored[:top_k], start=1)
    ]


__all__ = [
    "normalize_min_max",
    "reciprocal_rank_fusion",
    "weighted_score_fusion",
]
