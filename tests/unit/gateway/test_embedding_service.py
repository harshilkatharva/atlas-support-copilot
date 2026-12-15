"""Blind specification tests for EmbeddingService and GoogleEmbeddingProvider (M3, C2, P6)."""

from __future__ import annotations

import logging
import math
from types import SimpleNamespace
from typing import Any

import pytest

from core.config import get_settings, reset_settings
from gateway.embedding import (
    EmbeddingProvider,
    EmbeddingProviderManager,
    EmbeddingService,
    GoogleEmbeddingProvider,
)
from gateway.exceptions import (
    AtlasError,
    EmbeddingDimensionError,
    EmbeddingError,
    EmbeddingProviderError,
)
from gateway.observability import ObservabilityEvent
from gateway.pricing import PricingCalculator
from gateway.resilience import RetryPolicy


def _norm_vec(seed: int, dims: int = 768) -> list[float]:
    raw = [float((seed + i) % 7 + 1) for i in range(dims)]
    norm = math.sqrt(sum(x * x for x in raw))
    return [x / norm for x in raw]


class _FakeEmbeddingProvider:
    """Controllable EmbeddingProvider fake tracking batches, retries, and dimensions."""

    def __init__(
        self,
        *,
        dimensions: int = 768,
        fail_times: int = 0,
        always_fail: bool = False,
        wrong_dimensions: int | None = None,
    ) -> None:
        self._dimensions = dimensions
        self.fail_times = fail_times
        self.always_fail = always_fail
        self.wrong_dimensions = wrong_dimensions
        self.calls: list[list[str]] = []
        self._attempts = 0

    @property
    def provider_name(self) -> str:
        return "fake-gemini"

    @property
    def default_model(self) -> str:
        return "test-embedding-model"

    def validate_dimensions(self, dimensions: int) -> None:
        if dimensions <= 0:
            raise EmbeddingDimensionError(f"Invalid dimensions: {dimensions}")

    async def embed_batch(self, texts: list[str], normalize: bool = True) -> list[list[float]]:
        batch = list(texts)
        self.calls.append(batch)
        self._attempts += 1
        if self.always_fail:
            raise EmbeddingProviderError(
                "fake-gemini",
                "Simulated persistent Gemini embedding outage",
                retryable=False,
                status_code=500,
            )
        if self._attempts <= self.fail_times:
            raise EmbeddingProviderError(
                "fake-gemini",
                "Simulated transient 503 rate limit",
                retryable=True,
                status_code=503,
            )
        out_dims = self.wrong_dimensions if self.wrong_dimensions is not None else self._dimensions
        if normalize:
            return [_norm_vec(idx + len(t), out_dims) for idx, t in enumerate(batch)]
        return [
            [float((idx + len(t) + i) % 5 + 1) for i in range(out_dims)]
            for idx, t in enumerate(batch)
        ]


def test_fake_provider_satisfies_protocol() -> None:
    """EmbeddingProvider protocol accepts structural provider implementations."""
    provider: EmbeddingProvider = _FakeEmbeddingProvider()
    assert provider.provider_name == "fake-gemini"
    assert provider.default_model == "test-embedding-model"


async def test_embedding_service_batches_and_preserves_order() -> None:
    """EmbeddingService splits inputs according to batch_size and preserves exact order."""
    provider = _FakeEmbeddingProvider(dimensions=768)
    service = EmbeddingService(
        provider=provider,
        dimensions=768,
        batch_size=2,
        retry_policy=RetryPolicy(max_retries=1, initial_backoff=0.0, max_backoff=0.0, jitter=False),
    )

    texts = ["chunk zero", "chunk one", "chunk two", "chunk three", "chunk four"]
    vectors = await service.embed_documents(texts)

    assert len(vectors) == 5
    assert [len(b) for b in provider.calls] == [2, 2, 1]
    assert provider.calls == [
        ["chunk zero", "chunk one"],
        ["chunk two", "chunk three"],
        ["chunk four"],
    ]
    for vec in vectors:
        assert len(vec) == 768
        assert math.isclose(math.sqrt(sum(v * v for v in vec)), 1.0, rel_tol=1e-5)


async def test_embedding_service_caches_identical_queries_and_clears_cache() -> None:
    """Repeated identical queries hit deterministic cache and clear_cache resets hits."""
    provider = _FakeEmbeddingProvider(dimensions=768)
    service = EmbeddingService(
        provider=provider,
        dimensions=768,
        retry_policy=RetryPolicy(max_retries=1, initial_backoff=0.0, max_backoff=0.0, jitter=False),
        cache_maxsize=128,
    )

    first = await service.embed_query("What is Acme's active refund window?")
    second = await service.embed_query("What is Acme's active refund window?")
    third = await service.embed_query("What causes ACME-OTA-412?")

    assert first == second
    assert len(provider.calls) == 2
    assert service.cache_hits >= 1
    assert service.cache_misses >= 2
    assert third != first

    service.clear_cache()
    fourth = await service.embed_query("What is Acme's active refund window?")
    assert fourth == first
    assert len(provider.calls) == 3


async def test_embedding_service_retries_transient_errors_then_succeeds() -> None:
    """RetryPolicy retries transient provider failures and succeeds within retry budget."""
    provider = _FakeEmbeddingProvider(dimensions=768, fail_times=2)
    service = EmbeddingService(
        provider=provider,
        dimensions=768,
        retry_policy=RetryPolicy(max_retries=3, initial_backoff=0.0, max_backoff=0.0, jitter=False),
    )

    vec = await service.embed_query("ACME-OTA-412 rollback recovery")
    assert len(vec) == 768
    assert len(provider.calls) == 3


async def test_embedding_service_has_no_local_fallback_on_persistent_failure() -> None:
    """Persistent provider failures propagate as EmbeddingError without local fallback."""
    provider = _FakeEmbeddingProvider(dimensions=768, always_fail=True)
    service = EmbeddingService(
        provider=provider,
        dimensions=768,
        retry_policy=RetryPolicy(max_retries=2, initial_backoff=0.0, max_backoff=0.0, jitter=False),
    )

    with pytest.raises((EmbeddingProviderError, EmbeddingError, AtlasError)):
        await service.embed_query("Should never return a fake local fallback vector")

    with pytest.raises((EmbeddingProviderError, EmbeddingError, AtlasError)):
        await service.embed_documents(["doc chunk a", "doc chunk b"])


async def test_embedding_service_validates_dimensions_and_invalid_inputs() -> None:
    """EmbeddingService raises EmbeddingDimensionError on mismatch and error on blank input."""
    bad_dim_provider = _FakeEmbeddingProvider(dimensions=768, wrong_dimensions=384)
    service_bad_dim = EmbeddingService(
        provider=bad_dim_provider,
        dimensions=768,
        retry_policy=RetryPolicy(max_retries=0, initial_backoff=0.0, max_backoff=0.0, jitter=False),
    )

    with pytest.raises(EmbeddingDimensionError):
        await service_bad_dim.embed_query("dimension mismatch check")

    with pytest.raises(EmbeddingDimensionError):
        await service_bad_dim.embed_documents(["dimension mismatch batch"])

    good_provider = _FakeEmbeddingProvider(dimensions=768)
    service = EmbeddingService(provider=good_provider, dimensions=768)

    assert await service.embed_documents([]) == []
    assert len(good_provider.calls) == 0

    with pytest.raises((EmbeddingError, ValueError)):
        await service.embed_query("   ")

    with pytest.raises((EmbeddingError, ValueError)):
        await service.embed_documents(["valid chunk", "   "])


async def test_google_embedding_provider_uses_config_model_and_l2_normalizes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GoogleEmbeddingProvider reads configured embedding_model and L2-normalizes vectors."""
    captured_models: list[str] = []

    class _FakeAsyncModelsAPI:
        async def embed_content(self, *, model: str, contents: Any, config: Any = None) -> Any:
            del config
            captured_models.append(model)
            items = [contents] if isinstance(contents, str) else list(contents)
            embeddings = []
            for idx, _ in enumerate(items):
                vals = [0.0] * 768
                vals[0] = 3.0 + idx
                vals[1] = 4.0
                embeddings.append(SimpleNamespace(values=vals))
            return SimpleNamespace(embeddings=embeddings)

    fake_client: Any = SimpleNamespace(aio=SimpleNamespace(models=_FakeAsyncModelsAPI()))

    monkeypatch.setenv("EMBEDDING_MODEL", "custom-gemini-embed-from-env")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    reset_settings()
    try:
        settings = get_settings()
        assert settings.embedding_model == "custom-gemini-embed-from-env"

        provider = GoogleEmbeddingProvider(client=fake_client, dimensions=768)
        vectors = await provider.embed_batch(["hello atlas", "second chunk"], normalize=True)

        assert captured_models == ["custom-gemini-embed-from-env"]
        assert len(vectors) == 2
        for vec in vectors:
            assert len(vec) == 768
            norm = math.sqrt(sum(v * v for v in vec))
            assert math.isclose(norm, 1.0, rel_tol=1e-5)
    finally:
        reset_settings()


async def test_embedding_provider_manager_registration_routing_and_unknown_error() -> None:
    """EmbeddingProviderManager registers, resolves, routes by provider name, and rejects unknown."""
    primary = _FakeEmbeddingProvider(dimensions=768)

    class _NamedSecondaryProvider(_FakeEmbeddingProvider):
        @property
        def provider_name(self) -> str:
            return "secondary"

        @property
        def default_model(self) -> str:
            return "secondary-embed-v1"

        async def embed_batch(self, texts: list[str], normalize: bool = True) -> list[list[float]]:
            del normalize
            self.calls.append(list(texts))
            return [_norm_vec(1000 + len(t), self._dimensions) for t in texts]

    secondary = _NamedSecondaryProvider(dimensions=768)
    manager = EmbeddingProviderManager(
        provider=primary,
        dimensions=768,
        retry_policy=RetryPolicy(max_retries=0, initial_backoff=0.0, max_backoff=0.0, jitter=False),
    )
    manager.register_provider("secondary", secondary)

    assert manager.default_provider is not None
    assert "secondary" in manager.providers
    assert manager.get_provider() is primary
    assert manager.get_provider("secondary") is secondary

    with pytest.raises((EmbeddingError, KeyError, ValueError)):
        manager.get_provider("nonexistent-provider")

    # Route query and documents explicitly to secondary vs default provider.
    default_q = await manager.embed_query("shared query")
    secondary_q = await manager.embed_query("shared query", provider="secondary")
    assert default_q != secondary_q
    assert len(primary.calls) == 1
    assert len(secondary.calls) == 1

    sec_docs = await manager.embed_documents(["doc A", "doc B"], provider="secondary")
    assert len(sec_docs) == 2
    assert len(secondary.calls) == 2

    with pytest.raises((EmbeddingError, KeyError, ValueError)):
        await manager.embed_query("shared query", provider="nonexistent-provider")

    with pytest.raises((EmbeddingError, KeyError, ValueError)):
        await manager.embed_documents(["doc A"], provider="nonexistent-provider")


async def test_embedding_manager_tracks_cost_logs_usage_and_skips_cost_on_cache_hit(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """EmbeddingProviderManager computes USD cost from provider.last_usage, logs it, and skips cached queries."""

    class _UsageProvider(_FakeEmbeddingProvider):
        def __init__(self) -> None:
            super().__init__(dimensions=768)
            self.last_usage: dict[str, int] = {}

        @property
        def default_model(self) -> str:
            return "gemini-embedding-001"

        async def embed_batch(self, texts: list[str], normalize: bool = True) -> list[list[float]]:
            self.last_usage = {"prompt_tokens": 1000, "total_tokens": 1000}
            return await super().embed_batch(texts, normalize=normalize)

    provider = _UsageProvider()
    manager = EmbeddingProviderManager(
        provider=provider,
        dimensions=768,
        pricing_calculator=PricingCalculator(),
        retry_policy=RetryPolicy(max_retries=0, initial_backoff=0.0, max_backoff=0.0, jitter=False),
    )
    assert manager.total_cost_usd == 0.0

    with caplog.at_level(logging.INFO):
        await manager.embed_documents(["Acme refund policy chunk"])

    assert manager.total_cost_usd == pytest.approx(0.000015)

    success_event = ObservabilityEvent.EMBEDDING_REQUEST_SUCCESS
    matching = [
        rec
        for rec in caplog.records
        if getattr(rec, "event", None) in {success_event, getattr(success_event, "value", None)}
    ]
    assert len(matching) == 1
    rec = matching[0]
    assert getattr(rec, "prompt_tokens", None) == 1000
    assert getattr(rec, "total_tokens", None) == 1000
    assert getattr(rec, "cost_usd", None) == pytest.approx(0.000015)

    # Uncached query adds another $0.000015; repeat cached query does not add cost.
    await manager.embed_query("What is Acme's refund window?")
    assert manager.total_cost_usd == pytest.approx(0.000030)

    await manager.embed_query("What is Acme's refund window?")
    assert manager.cache_hits == 1
    assert manager.total_cost_usd == pytest.approx(0.000030)
