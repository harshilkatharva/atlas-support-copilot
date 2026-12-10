"""Google Gemini embedding provider adapter using the google-genai SDK."""

from __future__ import annotations

import math
from typing import Any

from google import genai
from google.genai import types

from core.config import get_settings
from gateway.exceptions import EmbeddingDimensionError, EmbeddingProviderError

GOOGLE_MAX_MODEL_DIMENSIONS: dict[str, int] = {
    "gemini-embedding-001": 3072,
    "models/gemini-embedding-001": 3072,
    "gemini-embedding-2": 3072,
    "models/gemini-embedding-2": 3072,
    "text-embedding-004": 768,
    "models/text-embedding-004": 768,
}


def _l2_normalize(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vector))
    if norm == 0.0:
        return vector
    return [x / norm for x in vector]


class GoogleEmbeddingProvider:
    """Google Gemini embedding adapter using the official google-genai SDK."""

    def __init__(
        self,
        client: genai.Client | None = None,
        model: str | None = None,
        api_key: str | None = None,
        dimensions: int | None = None,
    ) -> None:
        settings = get_settings()
        effective_key = api_key if api_key is not None else settings.gemini_api_key
        try:
            self.client: genai.Client = client or (
                genai.Client(api_key=effective_key) if effective_key else genai.Client()
            )
        except Exception as err:
            raise EmbeddingProviderError(
                "google",
                f"Failed to initialize Gemini client. Set GEMINI_API_KEY in environment: {err}",
            ) from err

        self.model: str = str(model or settings.embedding_model)
        self.dimensions: int = int(
            dimensions if dimensions is not None else settings.embedding_dimensions
        )
        self.last_usage: dict[str, int] | None = None

    @property
    def provider_name(self) -> str:
        return "google"

    @property
    def default_model(self) -> str:
        return get_settings().embedding_model

    @property
    def max_dimensions(self) -> int:
        clean_model = self.model.strip()
        return GOOGLE_MAX_MODEL_DIMENSIONS.get(
            clean_model, max(3072, get_settings().embedding_dimensions)
        )

    def validate_dimensions(self, dimensions: int) -> None:
        max_dim = self.max_dimensions
        if dimensions <= 0 or dimensions > max_dim:
            raise EmbeddingDimensionError(
                model=self.model,
                requested=dimensions,
                supported=max_dim,
            )
        self.dimensions = dimensions

    async def embed_batch(
        self,
        texts: list[str],
        normalize: bool = True,
    ) -> list[list[float]]:
        if not texts:
            return []

        config_kwargs: dict[str, Any] = {}
        if self.dimensions > 0:
            config_kwargs["output_dimensionality"] = self.dimensions
        config = types.EmbedContentConfig(**config_kwargs) if config_kwargs else None

        try:
            resp = await self.client.aio.models.embed_content(
                model=self.model,
                contents=texts,  # type: ignore[arg-type]
                config=config,
            )
        except Exception as err:
            status_code = getattr(err, "code", None) or getattr(err, "status_code", None)
            retryable = status_code in {408, 429, 500, 502, 503, 504} or any(
                term in str(err).lower()
                for term in ("429", "rate limit", "resource exhausted", "timeout", "unavailable")
            )
            raise EmbeddingProviderError(
                "google",
                str(err),
                retryable=retryable,
                status_code=status_code if isinstance(status_code, int) else None,
            ) from err

        embeddings: list[list[float]] = []
        raw_embeddings = getattr(resp, "embeddings", None)
        if raw_embeddings is not None:
            for emb in raw_embeddings:
                raw_values = getattr(emb, "values", None)
                if raw_values is not None:
                    embeddings.append([float(val) for val in raw_values])
        else:
            single_emb = getattr(resp, "embedding", None)
            if single_emb is not None:
                raw_values = getattr(single_emb, "values", None)
                if raw_values is not None:
                    embeddings.append([float(val) for val in raw_values])

        if len(embeddings) != len(texts):
            raise EmbeddingProviderError(
                "google",
                f"Gemini embedding API returned {len(embeddings)} vectors for {len(texts)} inputs.",
            )

        for vec in embeddings:
            if len(vec) != self.dimensions:
                raise EmbeddingDimensionError(
                    model=self.model,
                    requested=self.dimensions,
                    supported=len(vec),
                )

        if normalize:
            embeddings = [_l2_normalize(vec) for vec in embeddings]

        self._record_usage(resp, texts)
        return embeddings

    def _record_usage(self, resp: Any, texts: list[str]) -> None:
        metadata = getattr(resp, "metadata", None)
        billable_chars = getattr(metadata, "billable_character_count", None) if metadata else None
        est_tokens = max(1, sum(len(t) for t in texts) // 4)
        self.last_usage = {
            "prompt_tokens": est_tokens,
            "total_tokens": est_tokens,
            "billable_characters": (
                int(billable_chars) if billable_chars is not None else sum(len(t) for t in texts)
            ),
        }


__all__ = [
    "GOOGLE_MAX_MODEL_DIMENSIONS",
    "GoogleEmbeddingProvider",
    "_l2_normalize",
]
