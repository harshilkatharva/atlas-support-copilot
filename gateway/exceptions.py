"""Typed domain exceptions for Atlas gateway, ingestion, and retrieval."""

from __future__ import annotations


class AtlasError(Exception):
    """Base exception for all Atlas Support Copilot errors."""

    def __init__(self, message: str = "", *, retryable: bool = False) -> None:
        super().__init__(message)
        self.message = message
        self.retryable = retryable


class TenantIsolationError(AtlasError):
    """Raised when tenant context is missing, empty, or violates isolation boundaries."""


class EmbeddingError(AtlasError):
    """Base exception for embedding generation failures."""


class EmbeddingDimensionError(EmbeddingError):
    """Raised when embedding dimensionality does not match the expected configuration."""

    def __init__(
        self,
        message: str | None = None,
        *,
        model: str = "",
        requested: int = 0,
        supported: int = 0,
    ) -> None:
        if message is None:
            message = (
                f"Invalid embedding dimension {requested} for model '{model}' "
                f"(supported: {supported})."
            )
        super().__init__(message, retryable=False)
        self.model = model
        self.requested = requested
        self.supported = supported


class EmbeddingProviderError(EmbeddingError):
    """Raised when the upstream embedding provider fails or rejects a request."""

    def __init__(
        self,
        provider: str = "gemini",
        message: str | None = None,
        *,
        retryable: bool = False,
        status_code: int | None = None,
    ) -> None:
        if message is None:
            resolved_message = provider
            resolved_provider = "gemini"
        else:
            resolved_message = message
            resolved_provider = provider
        super().__init__(resolved_message, retryable=retryable)
        self.provider = resolved_provider
        self.status_code = status_code


class EmbeddingTimeoutError(EmbeddingError):
    """Raised when an embedding operation exceeds its configured timeout or deadline."""

    def __init__(self, message: str = "Embedding request timed out.") -> None:
        super().__init__(message, retryable=True)


class RetrievalError(AtlasError):
    """Base exception for retrieval pipeline failures."""


class RetrievalTimeoutError(RetrievalError):
    """Raised when a retrieval operation exceeds its configured timeout or deadline."""

    def __init__(self, message: str = "Retrieval request timed out.") -> None:
        super().__init__(message, retryable=True)


class VectorStoreError(RetrievalError):
    """Raised when a vector store / PostgreSQL operation fails."""

    def __init__(
        self,
        message: str,
        *,
        backend: str = "pgvector",
        retryable: bool = False,
    ) -> None:
        super().__init__(message, retryable=retryable)
        self.backend = backend


class IncompatibleEmbeddingError(RetrievalError):
    """Raised when query/chunk vector dimensions are incompatible with the vector store."""

    def __init__(
        self,
        message: str | None = None,
        *,
        requested: int = 0,
        supported: int = 0,
    ) -> None:
        if message is None:
            message = (
                f"Embedding dimension ({requested}) does not match store dimension ({supported})."
            )
        super().__init__(message, retryable=False)
        self.requested = requested
        self.supported = supported


class IngestionError(AtlasError):
    """Raised when document discovery, parsing, or chunking fails."""


__all__ = [
    "AtlasError",
    "EmbeddingDimensionError",
    "EmbeddingError",
    "EmbeddingProviderError",
    "EmbeddingTimeoutError",
    "IncompatibleEmbeddingError",
    "IngestionError",
    "RetrievalError",
    "RetrievalTimeoutError",
    "TenantIsolationError",
    "VectorStoreError",
]
