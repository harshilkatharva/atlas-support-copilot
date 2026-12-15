"""Live integration tests for GoogleEmbeddingProvider and EmbeddingService / EmbeddingProviderManager.

Gated by INTEGRATION_TEST=1 (via tests/conftest.py) and requires a valid GEMINI_API_KEY.
"""

from __future__ import annotations

import math
import os

import pytest

from core.config import get_settings
from gateway.embedding import (
    EmbeddingProviderManager,
    EmbeddingService,
    GoogleEmbeddingProvider,
)

pytestmark = pytest.mark.integration

_PLACEHOLDER_MARKERS = (
    "your-",
    "your_",
    "placeholder",
    "changeme",
    "replace",
    "dummy",
    "test-key",
)


def _require_gemini_api_key() -> str:
    """Validate GEMINI_API_KEY from config/environment and fail loudly if missing or invalid."""
    settings = get_settings()
    raw_key = getattr(settings, "gemini_api_key", None)
    if raw_key is not None and hasattr(raw_key, "get_secret_value"):
        api_key = str(raw_key.get_secret_value()).strip()
    elif isinstance(raw_key, str):
        api_key = raw_key.strip()
    else:
        api_key = ""

    if not api_key:
        api_key = os.getenv("GEMINI_API_KEY", "").strip()

    lowered = api_key.lower()
    if not api_key or len(api_key) < 10 or any(m in lowered for m in _PLACEHOLDER_MARKERS):
        pytest.fail(
            "INTEGRATION_TEST=1 requires a valid GEMINI_API_KEY in .env or the environment "
            "(read via core.config.get_settings())."
        )
    return api_key


def _cosine_similarity(vec_a: list[float], vec_b: list[float]) -> float:
    dot = sum(a * b for a, b in zip(vec_a, vec_b, strict=True))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def _assert_valid_normalized_vector(vec: list[float], expected_dims: int = 768) -> None:
    assert len(vec) == expected_dims
    assert all(isinstance(val, float) and math.isfinite(val) for val in vec)
    norm = math.sqrt(sum(val * val for val in vec))
    assert math.isclose(norm, 1.0, rel_tol=1e-3)


async def test_google_embedding_provider_live_embed_batch() -> None:
    """GoogleEmbeddingProvider calls live Gemini embeddings and returns 768-dim unit vectors."""
    _require_gemini_api_key()
    settings = get_settings()
    dims = settings.embedding_dimensions
    assert dims == 768

    provider = GoogleEmbeddingProvider(dimensions=dims)
    assert provider.provider_name
    assert provider.default_model == settings.embedding_model

    texts = [
        "Acme Cloud active refund policy allows refunds within 14 calendar days and <= 100 compute hours.",
        "Globex GLX-NCCL-003 indicates an InfiniBand RDMA link mismatch across 32-GPU pods.",
    ]
    vectors = await provider.embed_batch(texts, normalize=True)

    assert len(vectors) == 2
    for vec in vectors:
        _assert_valid_normalized_vector(vec, expected_dims=768)
    assert vectors[0] != vectors[1]


async def test_embedding_service_manager_live_batch_similarity_and_cache() -> None:
    """EmbeddingProviderManager / EmbeddingService batches live embeddings, preserves semantics, and caches queries."""
    _require_gemini_api_key()
    settings = get_settings()
    dims = settings.embedding_dimensions
    assert dims == 768

    manager = EmbeddingProviderManager(dimensions=dims, batch_size=2, cache_maxsize=64)
    assert isinstance(manager, EmbeddingService)

    docs = [
        "Acme refund policy grants full refunds within 14 calendar days when compute usage is at most 100 hours.",
        "To qualify for an Acme Cloud refund, submit your request within two weeks and keep GPU usage under 100 hours.",
        "Globex GLX-NCCL-003 indicates an InfiniBand RDMA link mismatch across 32-GPU distributed training pods.",
        "Initech INI-ACH-502 occurs when the nightly settlement ledger batch misses the 16:45 EST NACHA cutoff.",
    ]
    doc_vectors = await manager.embed_documents(docs)

    assert len(doc_vectors) == 4
    for vec in doc_vectors:
        _assert_valid_normalized_vector(vec, expected_dims=768)

    related_sim = _cosine_similarity(doc_vectors[0], doc_vectors[1])
    unrelated_globex_sim = _cosine_similarity(doc_vectors[0], doc_vectors[2])
    unrelated_initech_sim = _cosine_similarity(doc_vectors[0], doc_vectors[3])
    assert related_sim > unrelated_globex_sim
    assert related_sim > unrelated_initech_sim

    query_text = "What are Acme's refund window and compute hour limits?"
    hits_before = manager.cache_hits
    misses_before = manager.cache_misses

    query_vec_first = await manager.embed_query(query_text)
    _assert_valid_normalized_vector(query_vec_first, expected_dims=768)
    assert manager.cache_misses == misses_before + 1
    assert manager.total_cost_usd > 0.0
    assert _cosine_similarity(query_vec_first, doc_vectors[0]) > _cosine_similarity(
        query_vec_first, doc_vectors[2]
    )

    cost_before_cache_hit = manager.total_cost_usd
    query_vec_second = await manager.embed_query(query_text)
    assert query_vec_second == query_vec_first
    assert manager.cache_hits == hits_before + 1
    assert manager.cache_misses == misses_before + 1
    assert manager.total_cost_usd == cost_before_cache_hit
