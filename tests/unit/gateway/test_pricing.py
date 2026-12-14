"""Blind specification tests for gateway.pricing (ModelPrice, PRICING_TABLE, PricingCalculator)."""

from __future__ import annotations

import pytest

from gateway.pricing import PRICING_TABLE, ModelPrice, PricingCalculator


def test_pricing_table_and_model_price_contract() -> None:
    """PRICING_TABLE exposes ModelPrice entries with non-negative million-token rates."""
    assert isinstance(PRICING_TABLE, dict)
    assert len(PRICING_TABLE) >= 1
    for model_name, price in PRICING_TABLE.items():
        assert isinstance(model_name, str) and model_name
        assert isinstance(price, ModelPrice)
        assert price.prompt_cost_per_million >= 0.0
        assert price.completion_cost_per_million >= 0.0


def test_pricing_calculator_lookup_and_cost_arithmetic() -> None:
    """PricingCalculator resolves Gemini/local models and computes exact USD cost."""
    calc = PricingCalculator()

    gemini_price = calc.get_price("gemini-3.5-flash-lite")
    assert isinstance(gemini_price, ModelPrice)
    assert gemini_price.prompt_cost_per_million > 0.0
    assert gemini_price.completion_cost_per_million > 0.0

    expected_cost = (1_000_000 / 1_000_000) * gemini_price.prompt_cost_per_million + (
        500_000 / 1_000_000
    ) * gemini_price.completion_cost_per_million
    actual_cost = calc.calculate_cost(
        "gemini-3.5-flash-lite",
        input_tokens=1_000_000,
        output_tokens=500_000,
    )
    assert actual_cost == pytest.approx(expected_cost)
    assert actual_cost > 0.0

    assert calc.calculate_cost("gemini-3.5-flash-lite", input_tokens=0, output_tokens=0) == 0.0

    # Local / fallback models such as Ollama should cost $0.00 or return a valid ModelPrice.
    ollama_cost = calc.calculate_cost("qwen2.5:3b", input_tokens=2000, output_tokens=500)
    assert ollama_cost == 0.0
