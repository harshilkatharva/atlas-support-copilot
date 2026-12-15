"""Token counting utilities for bounded session memory."""

from __future__ import annotations

import math
from typing import Any, Protocol, runtime_checkable

from .models import MemoryMessage


@runtime_checkable
class TokenCounter(Protocol):
    """Protocol for estimating token counts on text and conversation turns."""

    def count(self, text: str) -> int:
        """Count tokens in plain text."""
        ...

    def count_message(self, message: MemoryMessage) -> int:
        """Count tokens for a message including role framing overhead."""
        ...


class HeuristicTokenCounter:
    """Character-ratio fallback token counter (~4 chars per token)."""

    def __init__(self, chars_per_token: float = 4.0) -> None:
        if chars_per_token <= 0:
            raise ValueError("chars_per_token must be positive.")
        self.chars_per_token = chars_per_token

    def count(self, text: str) -> int:
        if not text:
            return 0
        return max(1, math.ceil(len(text) / self.chars_per_token))

    def count_message(self, message: MemoryMessage) -> int:
        formatted = f"{message.role}: {message.content}\n"
        return self.count(formatted) + 3


class TiktokenCounter:
    """Accurate token counter backed by tiktoken encodings."""

    def __init__(self, encoding_name: str = "cl100k_base") -> None:
        import tiktoken

        self._encoding: Any = tiktoken.get_encoding(encoding_name)

    def count(self, text: str) -> int:
        if not text:
            return 0
        return len(self._encoding.encode(text))

    def count_message(self, message: MemoryMessage) -> int:
        formatted = f"{message.role}: {message.content}\n"
        return self.count(formatted) + 3


def get_default_token_counter() -> TiktokenCounter | HeuristicTokenCounter:
    """Return TiktokenCounter if available, otherwise HeuristicTokenCounter."""
    try:
        return TiktokenCounter()
    except Exception:
        return HeuristicTokenCounter()


__all__ = [
    "HeuristicTokenCounter",
    "TiktokenCounter",
    "TokenCounter",
    "get_default_token_counter",
]
