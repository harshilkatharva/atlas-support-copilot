"""Protocol definition for pluggable LLM chat/completion providers."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Protocol, runtime_checkable

from pydantic import BaseModel

from .models import ChatMessage, LLMResponse


@runtime_checkable
class LLMProvider(Protocol):
    """Protocol that all hosted and fallback LLM adapters must satisfy."""

    @property
    def provider_name(self) -> str:
        """Short unique identifier for this provider (e.g. 'google')."""
        ...

    @property
    def default_model(self) -> str:
        """Default configured chat model for this provider."""
        ...

    async def complete(
        self,
        messages: list[ChatMessage],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        response_schema: type[BaseModel] | None = None,
    ) -> LLMResponse:
        """Generate a single non-streaming completion for the given messages."""
        ...

    def stream(
        self,
        messages: list[ChatMessage],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> AsyncIterator[str]:
        """Yield incremental text deltas for the given messages."""
        ...


__all__ = ["LLMProvider"]
