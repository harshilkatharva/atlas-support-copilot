"""Provider-managed embedding gateway with batching, retries, and LRU caching."""

from __future__ import annotations

import contextlib
import logging
import time
from collections import OrderedDict
from typing import Any

from core.config import get_settings
from gateway.exceptions import (
    EmbeddingDimensionError,
    EmbeddingProviderError,
    EmbeddingTimeoutError,
)
from gateway.observability import ObservabilityEvent, get_logger, safe_log
from gateway.pricing import PricingCalculator
from gateway.resilience import RetryPolicy, execute_with_retry

from .google_provider import GoogleEmbeddingProvider
from .protocol import EmbeddingProvider

_logger = get_logger("atlas.gateway.embedding")


class EmbeddingProviderManager:
    """Registry and single gateway entry point for hosted embedding providers.

    Routes embedding requests to registered providers with batching, jittered retries,
    strict vector-dimension validation, and deterministic query-embedding caching.
    Uses configured hosted embedding models only (no local embedding fallback).
    """

    def __init__(
        self,
        provider: EmbeddingProvider | str | None = None,
        *,
        providers: dict[str, EmbeddingProvider] | None = None,
        default_provider: str | None = None,
        model: str | None = None,
        dimensions: int | None = None,
        batch_size: int | None = None,
        retry_policy: RetryPolicy | None = None,
        cache_maxsize: int | None = None,
        pricing_calculator: PricingCalculator | None = None,
    ) -> None:
        settings = get_settings()
        self.model: str = str(model or settings.embedding_model)
        self.dimensions: int = int(
            dimensions if dimensions is not None else settings.embedding_dimensions
        )
        self.batch_size: int = int(
            batch_size if batch_size is not None else settings.ingest_embedding_batch_size
        )
        if self.dimensions <= 0:
            raise EmbeddingDimensionError(
                model=self.model,
                requested=self.dimensions,
                supported=settings.embedding_dimensions,
            )
        if self.batch_size <= 0:
            raise ValueError("batch_size must be greater than 0.")

        self.providers: dict[str, EmbeddingProvider] = {}
        self.default_provider: str | None = default_provider

        if providers is not None:
            for name, prov in providers.items():
                self.register_provider(name, prov)

        if provider is not None:
            if isinstance(provider, str):
                self.default_provider = provider.strip() or "google"
                if self.default_provider not in self.providers:
                    self._init_default_providers()
            else:
                prov_name = getattr(provider, "provider_name", "custom")
                self.register_provider(prov_name, provider)
                self.default_provider = prov_name
        elif not self.providers:
            self._init_default_providers()

        if self.default_provider is None:
            self.default_provider = (
                "google" if "google" in self.providers else next(iter(self.providers), "google")
            )

        if self.default_provider in self.providers:
            self.providers[self.default_provider].validate_dimensions(self.dimensions)

        self.retry_policy = retry_policy or RetryPolicy(
            max_retries=settings.embedding_max_retries,
            initial_backoff=settings.embedding_initial_backoff,
            max_backoff=settings.embedding_max_backoff,
            timeout_seconds=settings.embedding_timeout_seconds,
        )

        self._cache_maxsize: int = int(
            cache_maxsize if cache_maxsize is not None else settings.embedding_cache_size
        )
        self._query_cache: OrderedDict[tuple[str, str, int, str], list[float]] = OrderedDict()
        self.cache_hits: int = 0
        self.cache_misses: int = 0
        self.total_usage: dict[str, int] = {"prompt_tokens": 0, "total_tokens": 0}
        self.pricing_calculator = pricing_calculator or PricingCalculator()
        self.total_cost_usd: float = 0.0
        self.last_request_cost_usd: float = 0.0
        self.last_request_tokens: int = 0

    def _init_default_providers(self) -> dict[str, EmbeddingProvider]:
        """Initialize configured default hosted embedding providers."""
        with contextlib.suppress(Exception):
            google_provider = GoogleEmbeddingProvider(
                model=self.model,
                dimensions=self.dimensions,
            )
            self.register_provider("google", google_provider)
        return self.providers

    def register_provider(self, name: str, provider: EmbeddingProvider) -> None:
        """Register or replace an embedding provider adapter under `name`."""
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("Provider name cannot be empty.")
        provider.validate_dimensions(self.dimensions)
        self.providers[clean_name] = provider
        if self.default_provider is None:
            self.default_provider = clean_name

    def get_provider(self, name: str | None = None) -> EmbeddingProvider:
        """Resolve a registered embedding provider by name or default."""
        target = (name or self.default_provider or "google").strip()
        provider = self.providers.get(target)
        if provider is None:
            if target == "google":
                google_provider = GoogleEmbeddingProvider(
                    model=self.model,
                    dimensions=self.dimensions,
                )
                self.register_provider("google", google_provider)
                return google_provider
            raise EmbeddingProviderError(
                target,
                f"Embedding provider '{target}' is not registered.",
            )
        return provider

    @property
    def provider(self) -> EmbeddingProvider:
        """Return the currently active default embedding provider."""
        return self.get_provider()

    def clear_cache(self) -> None:
        """Clear the deterministic query embedding LRU cache."""
        self._query_cache.clear()
        self.cache_hits = 0
        self.cache_misses = 0

    async def embed_documents(
        self,
        texts: list[str],
        *,
        provider: str | None = None,
        batch_size: int | None = None,
        normalize: bool = True,
    ) -> list[list[float]]:
        """Embed document chunks in batches with retries and strict dimension checks."""
        if not texts:
            return []

        for idx, item in enumerate(texts):
            if not isinstance(item, str) or not item.strip():
                raise ValueError(f"Input text at index {idx} cannot be empty or whitespace only.")

        effective_batch_size = batch_size if batch_size is not None else self.batch_size
        if effective_batch_size <= 0:
            raise ValueError("batch_size must be greater than 0.")

        active_provider = self.get_provider(provider)
        start_time = time.perf_counter()
        safe_log(
            _logger,
            logging.INFO,
            "Starting batched embedding request",
            event=ObservabilityEvent.EMBEDDING_REQUEST_START,
            provider=active_provider.provider_name,
            model=self.model,
            dimensions=self.dimensions,
            total_inputs=len(texts),
            batch_size=effective_batch_size,
        )

        total_batches = (len(texts) + effective_batch_size - 1) // effective_batch_size
        batch_policy = (
            RetryPolicy(
                max_retries=self.retry_policy.max_retries,
                initial_backoff=self.retry_policy.initial_backoff,
                max_backoff=self.retry_policy.max_backoff,
                backoff_multiplier=self.retry_policy.backoff_multiplier,
                jitter=self.retry_policy.jitter,
                timeout_seconds=min(self.retry_policy.timeout_seconds, 10.0),
            )
            if len(texts) == 1 and self.retry_policy.timeout_seconds > 10.0
            else self.retry_policy
        )
        attempt_budget = max(1, total_batches + max(0, batch_policy.max_retries))
        deadline = time.monotonic() + (
            batch_policy.timeout_seconds * attempt_budget
            + (batch_policy.max_backoff * max(0, batch_policy.max_retries))
        )
        vectors: list[list[float]] = []
        request_prompt_tokens = 0
        request_total_tokens = 0

        try:
            for start_idx in range(0, len(texts), effective_batch_size):
                batch = texts[start_idx : start_idx + effective_batch_size]

                def _make_call(
                    sub_batch: list[str],
                    target_provider: EmbeddingProvider = active_provider,
                ) -> Any:
                    async def _call() -> list[list[float]]:
                        return await target_provider.embed_batch(sub_batch, normalize=normalize)

                    return _call

                def _on_retry(
                    attempt: int,
                    exc: Exception,
                    delay: float,
                    target_provider: EmbeddingProvider = active_provider,
                ) -> None:
                    safe_log(
                        _logger,
                        logging.WARNING,
                        f"Retrying embedding batch ({attempt}/{batch_policy.max_retries}): {exc}",
                        event=ObservabilityEvent.EMBEDDING_RETRY,
                        provider=target_provider.provider_name,
                        attempt=attempt,
                        delay_seconds=round(delay, 3),
                    )

                batch_vectors = await execute_with_retry(
                    _make_call(batch),
                    batch_policy,
                    deadline=deadline,
                    on_retry=_on_retry,
                    timeout_exception_class=EmbeddingTimeoutError,
                )

                if len(batch_vectors) != len(batch):
                    raise EmbeddingProviderError(
                        active_provider.provider_name,
                        f"Provider returned {len(batch_vectors)} vectors for batch of size {len(batch)}.",
                    )

                for vec in batch_vectors:
                    if len(vec) != self.dimensions:
                        raise EmbeddingDimensionError(
                            model=self.model,
                            requested=self.dimensions,
                            supported=len(vec),
                        )

                vectors.extend(batch_vectors)

                provider_usage = getattr(active_provider, "last_usage", None)
                if isinstance(provider_usage, dict):
                    batch_prompt = int(provider_usage.get("prompt_tokens", 0))
                    batch_total = int(provider_usage.get("total_tokens", batch_prompt))
                    request_prompt_tokens += batch_prompt
                    request_total_tokens += batch_total
                    self.total_usage["prompt_tokens"] += batch_prompt
                    self.total_usage["total_tokens"] += batch_total

            request_cost_usd = self.pricing_calculator.calculate_cost(
                self.model,
                prompt_tokens=request_prompt_tokens,
                completion_tokens=0,
            )
            self.last_request_cost_usd = round(request_cost_usd, 8)
            self.last_request_tokens = request_prompt_tokens
            self.total_cost_usd = round(self.total_cost_usd + request_cost_usd, 8)

            latency_ms = round((time.perf_counter() - start_time) * 1000, 2)
            safe_log(
                _logger,
                logging.INFO,
                "Completed embedding request",
                event=ObservabilityEvent.EMBEDDING_REQUEST_SUCCESS,
                provider=active_provider.provider_name,
                model=self.model,
                total_inputs=len(texts),
                prompt_tokens=request_prompt_tokens,
                total_tokens=request_total_tokens,
                cost_usd=request_cost_usd,
                latency_ms=latency_ms,
            )
            return vectors
        except Exception as err:
            latency_ms = round((time.perf_counter() - start_time) * 1000, 2)
            safe_log(
                _logger,
                logging.ERROR,
                f"Embedding request failed: {err}",
                event=ObservabilityEvent.EMBEDDING_REQUEST_FAILED,
                provider=active_provider.provider_name,
                model=self.model,
                latency_ms=latency_ms,
            )
            raise

    async def embed_query_with_usage(
        self,
        query: str,
        *,
        provider: str | None = None,
    ) -> tuple[list[float], float, int]:
        """Embed a single search query and return `(vector, cost_usd, prompt_tokens)`."""
        clean_query = query.strip()
        if not clean_query:
            raise ValueError("Query cannot be empty.")

        active_provider = self.get_provider(provider)
        cache_key = (
            active_provider.provider_name,
            self.model,
            self.dimensions,
            clean_query,
        )
        if self._cache_maxsize > 0 and cache_key in self._query_cache:
            self.cache_hits += 1
            self._query_cache.move_to_end(cache_key)
            self.last_request_cost_usd = 0.0
            self.last_request_tokens = 0
            safe_log(
                _logger,
                logging.DEBUG,
                "Embedding query cache hit",
                event=ObservabilityEvent.EMBEDDING_CACHE_HIT,
                provider=active_provider.provider_name,
                model=self.model,
            )
            return list(self._query_cache[cache_key]), 0.0, 0

        self.cache_misses += 1
        vectors = await self.embed_documents(
            [clean_query],
            provider=provider,
            batch_size=1,
            normalize=True,
        )
        vec = vectors[0]
        cost_usd = self.last_request_cost_usd
        prompt_tokens = self.last_request_tokens

        if self._cache_maxsize > 0:
            self._query_cache[cache_key] = list(vec)
            self._query_cache.move_to_end(cache_key)
            while len(self._query_cache) > self._cache_maxsize:
                self._query_cache.popitem(last=False)

        return list(vec), cost_usd, prompt_tokens

    async def embed_query(self, query: str, *, provider: str | None = None) -> list[float]:
        """Embed a single search query with deterministic LRU caching."""
        vec, _, _ = await self.embed_query_with_usage(query, provider=provider)
        return vec


EmbeddingService = EmbeddingProviderManager

__all__ = [
    "EmbeddingProviderManager",
    "EmbeddingService",
]
