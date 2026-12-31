"""Pydantic v2 request/response models for the LLM gateway layer."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


class ChatMessage(BaseModel):
    """Single message turn passed into an LLM provider."""

    role: Literal["system", "user", "assistant", "tool"]
    content: str
    pinned: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _reject_pinned_system_message(self) -> ChatMessage:
        if self.pinned and self.role == "system":
            raise ValueError("System messages cannot be pinned.")
        return self


class LLMUsage(BaseModel):
    """Token accounting and USD cost metadata reported by an LLM completion."""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cost_usd: float = 0.0


class LLMResponse(BaseModel):
    """Normalized completion payload returned by LLMProvider and LLMProviderManager."""

    content: str
    model: str
    provider: str
    usage: LLMUsage = Field(default_factory=LLMUsage)
    latency_ms: float = 0.0
    finish_reason: str | None = None
    parsed: Any = None
    fallback_used: bool = False
    raw_metadata: dict[str, Any] = Field(default_factory=dict)


def format_chat_message_content(msg: ChatMessage) -> str:
    """Render message content for LLM providers, tagging already-pinned history turns."""
    if msg.pinned and not msg.content.lstrip().startswith("[PINNED]"):
        return f"[PINNED] {msg.content}"
    return msg.content


__all__ = [
    "ChatMessage",
    "LLMResponse",
    "LLMUsage",
    "format_chat_message_content",
]
