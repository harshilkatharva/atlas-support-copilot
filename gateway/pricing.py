"""Model pricing catalog and USD cost calculation utilities."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ModelPrice:
    """Per-million token rates (USD) for prompt and completion tokens."""

    prompt_cost_per_million: float
    completion_cost_per_million: float


PRICING_TABLE: dict[str, ModelPrice] = {
    "gemini-3.5-flash-lite": ModelPrice(
        prompt_cost_per_million=0.10,
        completion_cost_per_million=0.40,
    ),
    "gemini-3.1-flash-lite": ModelPrice(
        prompt_cost_per_million=0.10,
        completion_cost_per_million=0.40,
    ),
    "gemini-2.5-flash-lite": ModelPrice(
        prompt_cost_per_million=0.10,
        completion_cost_per_million=0.40,
    ),
    "gemini-2.5-flash": ModelPrice(
        prompt_cost_per_million=0.30,
        completion_cost_per_million=2.50,
    ),
    "gemini-embedding-001": ModelPrice(
        prompt_cost_per_million=0.015,
        completion_cost_per_million=0.0,
    ),
    "qwen2.5:3b": ModelPrice(
        prompt_cost_per_million=0.0,
        completion_cost_per_million=0.0,
    ),
    "llama3.2:3b": ModelPrice(
        prompt_cost_per_million=0.0,
        completion_cost_per_million=0.0,
    ),
}

_ZERO_PRICE = ModelPrice(prompt_cost_per_million=0.0, completion_cost_per_million=0.0)
_DEFAULT_GEMINI_CHAT_PRICE = ModelPrice(
    prompt_cost_per_million=0.10,
    completion_cost_per_million=0.40,
)
_DEFAULT_GEMINI_EMBEDDING_PRICE = ModelPrice(
    prompt_cost_per_million=0.015,
    completion_cost_per_million=0.0,
)


class PricingCalculator:
    """Computes request USD spend from model token counts."""

    def __init__(self, pricing_table: dict[str, ModelPrice] | None = None) -> None:
        self._table: dict[str, ModelPrice] = dict(
            pricing_table if pricing_table is not None else PRICING_TABLE
        )

    def get_price(self, model: str) -> ModelPrice:
        """Resolve ModelPrice for a model identifier."""
        clean = model.strip().lower()
        if clean.startswith("models/"):
            clean = clean.removeprefix("models/")

        if clean in self._table:
            return self._table[clean]

        for key, price in self._table.items():
            if clean.startswith(key.lower()):
                return price

        if "gemini" in clean:
            if "embedding" in clean:
                return _DEFAULT_GEMINI_EMBEDDING_PRICE
            return _DEFAULT_GEMINI_CHAT_PRICE

        return _ZERO_PRICE

    def calculate_cost(
        self,
        model: str,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        *,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
    ) -> float:
        """Calculate total USD cost for prompt/input and completion/output token counts."""
        price = self.get_price(model)
        resolved_prompt = prompt_tokens if prompt_tokens is not None else (input_tokens or 0)
        resolved_completion = (
            completion_tokens if completion_tokens is not None else (output_tokens or 0)
        )
        safe_prompt = max(0, int(resolved_prompt))
        safe_completion = max(0, int(resolved_completion))
        total = (
            safe_prompt * price.prompt_cost_per_million
            + safe_completion * price.completion_cost_per_million
        ) / 1_000_000.0
        return round(total, 8)


__all__ = [
    "PRICING_TABLE",
    "ModelPrice",
    "PricingCalculator",
]
