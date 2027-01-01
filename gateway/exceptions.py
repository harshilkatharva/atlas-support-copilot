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


class LLMError(AtlasError):
    """Base exception for chat/completion model gateway errors."""


class LLMProviderError(LLMError):
    """Raised when an upstream LLM provider fails or rejects a request."""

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


class LLMTimeoutError(LLMError):
    """Raised when an LLM request exceeds its configured timeout or deadline."""

    def __init__(self, message: str = "LLM request timed out.") -> None:
        super().__init__(message, retryable=True)


class LLMValidationError(LLMError):
    """Raised when LLM request inputs fail validation."""

    def __init__(self, message: str = "Invalid LLM request.") -> None:
        super().__init__(message, retryable=False)


class MemoryError(AtlasError):
    """Base exception for session memory storage and compaction errors."""


class MemoryValidationError(MemoryError):
    """Raised when session memory arguments fail validation."""

    def __init__(self, message: str = "Invalid session memory input.") -> None:
        super().__init__(message, retryable=False)


class ToolError(AtlasError):
    """Base exception for MCP tool validation and execution errors."""


class ToolValidationError(ToolError):
    """Raised when tool names or Pydantic v2 tool arguments fail validation."""

    def __init__(self, message: str = "Invalid tool arguments.") -> None:
        super().__init__(message, retryable=False)


class ToolExecutionError(ToolError):
    """Raised when an MCP tool or mock backend call fails."""

    def __init__(
        self,
        message: str = "Tool execution failed.",
        *,
        tool_name: str = "",
        status_code: int | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message, retryable=retryable)
        self.tool_name = tool_name
        self.status_code = status_code


class ToolTimeoutError(ToolExecutionError):
    """Raised when an MCP tool execution exceeds its configured timeout or deadline."""

    def __init__(
        self,
        message: str = "Tool request timed out.",
        *,
        tool_name: str = "",
    ) -> None:
        super().__init__(
            message,
            tool_name=tool_name,
            status_code=504,
            retryable=True,
        )


class AgentError(AtlasError):
    """Base exception for agent planning and runtime orchestration errors."""


class AgentCapExceededError(AgentError):
    """Raised when an agent execution exceeds a configured hard cap."""

    def __init__(
        self,
        cap_type: str,
        message: str | None = None,
    ) -> None:
        super().__init__(message or f"Agent {cap_type} cap exceeded.", retryable=False)
        self.cap_type = cap_type


class ApprovalError(AgentError):
    """Base exception for human-in-the-loop approval checkpoint errors."""


class ApprovalNotFoundError(ApprovalError):
    """Raised when an approval checkpoint does not exist for the authenticated tenant."""

    def __init__(
        self,
        approval_id: str,
        message: str | None = None,
    ) -> None:
        super().__init__(
            message or f"Approval request '{approval_id}' was not found.",
            retryable=False,
        )
        self.approval_id = approval_id


class ApprovalConflictError(ApprovalError):
    """Raised when deciding an approval checkpoint that has already been decided."""

    def __init__(
        self,
        approval_id: str,
        current_status: str = "decided",
        message: str | None = None,
    ) -> None:
        super().__init__(
            message
            or f"Approval request '{approval_id}' is already finalized (status={current_status}).",
            retryable=False,
        )
        self.approval_id = approval_id
        self.current_status = current_status


class GuardrailViolationError(AtlasError):
    """Raised when input or output fails safety/policy guardrail checks."""

    def __init__(
        self,
        message: str = "Request blocked by safety guardrails.",
        *,
        category: str = "policy",
    ) -> None:
        super().__init__(message, retryable=False)
        self.category = category


class BudgetExceededError(AtlasError):
    """Raised when request, per-tenant daily, global daily, or project spend caps are exceeded."""

    def __init__(
        self,
        message: str | None = None,
        *,
        scope: str = "request",
        spent_usd: float = 0.0,
        limit_usd: float = 0.0,
    ) -> None:
        super().__init__(
            message
            or f"Spend cap exceeded for scope '{scope}' (spent=${spent_usd:.6f}, limit=${limit_usd:.6f}).",
            retryable=False,
        )
        self.scope = scope
        self.spent_usd = spent_usd
        self.limit_usd = limit_usd


class RateLimitExceededError(AtlasError):
    """Raised when a tenant exceeds its configured requests-per-minute quota."""

    def __init__(
        self,
        tenant_id: str,
        *,
        retry_after_seconds: float = 1.0,
        message: str | None = None,
    ) -> None:
        super().__init__(
            message or f"Rate limit exceeded for tenant '{tenant_id}'.",
            retryable=True,
        )
        self.tenant_id = tenant_id
        self.retry_after_seconds = max(0.1, float(retry_after_seconds))


def sanitize_public_error_message(exc: Exception) -> str:
    """Return a client-safe error message without internal DB, host, or stack details."""
    safe_types = (
        TenantIsolationError,
        MemoryValidationError,
        ToolValidationError,
        ApprovalNotFoundError,
        ApprovalConflictError,
        AgentCapExceededError,
        GuardrailViolationError,
        BudgetExceededError,
        RateLimitExceededError,
        LLMValidationError,
    )
    if isinstance(exc, safe_types):
        return str(exc) or exc.__class__.__name__

    timeout_types = (
        TimeoutError,
        EmbeddingTimeoutError,
        RetrievalTimeoutError,
        LLMTimeoutError,
        ToolTimeoutError,
    )
    return (
        "Request timed out while processing your request. Please try again."
        if isinstance(exc, timeout_types)
        else "Service temporarily unavailable. Please try again later."
    )


__all__ = [
    "AgentCapExceededError",
    "AgentError",
    "ApprovalConflictError",
    "ApprovalError",
    "ApprovalNotFoundError",
    "AtlasError",
    "BudgetExceededError",
    "EmbeddingDimensionError",
    "EmbeddingError",
    "EmbeddingProviderError",
    "EmbeddingTimeoutError",
    "GuardrailViolationError",
    "IncompatibleEmbeddingError",
    "IngestionError",
    "LLMError",
    "LLMProviderError",
    "LLMTimeoutError",
    "LLMValidationError",
    "MemoryError",
    "MemoryValidationError",
    "RateLimitExceededError",
    "RetrievalError",
    "RetrievalTimeoutError",
    "TenantIsolationError",
    "ToolError",
    "ToolExecutionError",
    "ToolTimeoutError",
    "ToolValidationError",
    "VectorStoreError",
    "sanitize_public_error_message",
]
