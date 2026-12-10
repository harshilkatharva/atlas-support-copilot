"""Modular embedding provider gateway package."""

from .google_provider import GOOGLE_MAX_MODEL_DIMENSIONS, GoogleEmbeddingProvider
from .manager import EmbeddingProviderManager, EmbeddingService
from .protocol import EmbeddingProvider

__all__ = [
    "GOOGLE_MAX_MODEL_DIMENSIONS",
    "EmbeddingProvider",
    "EmbeddingProviderManager",
    "EmbeddingService",
    "GoogleEmbeddingProvider",
]
