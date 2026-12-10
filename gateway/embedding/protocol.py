"""Protocol contract for hosted embedding model providers."""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class EmbeddingProvider(Protocol):
    """Protocol that all embedding provider adapters must satisfy."""

    @property
    def provider_name(self) -> str:
        """Short unique identifier for the embedding provider (e.g. 'google')."""
        ...

    @property
    def default_model(self) -> str:
        """Default configured embedding model name for this provider."""
        ...

    def validate_dimensions(self, dimensions: int) -> None:
        """Validate requested vector dimensionality against model limits."""
        ...

    async def embed_batch(
        self,
        texts: list[str],
        normalize: bool = True,
    ) -> list[list[float]]:
        """Embed a batch of texts in input order."""
        ...


__all__ = ["EmbeddingProvider"]
