"""Blind specification tests for gateway.resilience (extract_retry_after & execute_with_retry)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from gateway.exceptions import EmbeddingProviderError
from gateway.resilience import RetryPolicy, execute_with_retry, extract_retry_after


class _HeaderError(Exception):
    """Test exception carrying HTTP Retry-After headers directly or via .response."""

    def __init__(
        self,
        message: str,
        *,
        headers: dict[str, str] | None = None,
        response: Any = None,
    ) -> None:
        super().__init__(message)
        if headers is not None:
            self.headers = headers
        if response is not None:
            self.response = response


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (_HeaderError("HTTP 429", headers={"Retry-After": "5"}), 5.0),
        (
            _HeaderError("HTTP 429", response=SimpleNamespace(headers={"Retry-After": "5"})),
            5.0,
        ),
        (RuntimeError("retry-after: 4.5s"), 4.5),
        (RuntimeError("429 RESOURCE_EXHAUSTED ... Please retry in 5s."), 5.0),
        (RuntimeError("Please retry in 47.305s."), 47.305),
        (RuntimeError("{'retryDelay': '47s'}"), 47.0),
        (RuntimeError("Please retry in 2m"), 120.0),
        (RuntimeError("Please retry in 20h36m54.5s."), 74214.5),
        (RuntimeError("Non-retryable validation failure without delay hint"), None),
    ],
)
def test_extract_retry_after_parses_headers_and_gemini_durations(
    error: Exception,
    expected: float | None,
) -> None:
    """extract_retry_after parses HTTP headers, retry-after text, retryDelay, and compound durations."""
    parsed = extract_retry_after(error)
    if expected is None:
        assert parsed is None
    else:
        assert parsed == pytest.approx(expected)


async def test_execute_with_retry_honors_retry_after_and_caps_at_max_backoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """execute_with_retry sleeps for Gemini Retry-After duration (capped by max_backoff) before retrying."""
    sleep_delays: list[float] = []

    async def _fake_sleep(seconds: float) -> None:
        sleep_delays.append(seconds)

    monkeypatch.setattr("asyncio.sleep", _fake_sleep)

    policy = RetryPolicy(
        max_retries=2,
        initial_backoff=0.5,
        max_backoff=10.0,
        timeout_seconds=30.0,
    )

    attempts = 0

    async def _op_5s() -> str:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise EmbeddingProviderError(
                "gemini",
                "429 RESOURCE_EXHAUSTED: Quota exceeded. Please retry in 5s.",
                retryable=True,
                status_code=429,
            )
        return "ok"

    result = await execute_with_retry(_op_5s, policy)
    assert result == "ok"
    assert attempts == 2
    assert sleep_delays == [pytest.approx(5.0)]

    # Retry-After larger than max_backoff is capped at policy.max_backoff.
    sleep_delays.clear()
    capped_attempts = 0

    async def _op_47s() -> str:
        nonlocal capped_attempts
        capped_attempts += 1
        if capped_attempts == 1:
            raise EmbeddingProviderError(
                "gemini",
                "429 RESOURCE_EXHAUSTED: Please retry in 47s.",
                retryable=True,
                status_code=429,
            )
        return "recovered"

    capped_result = await execute_with_retry(_op_47s, policy)
    assert capped_result == "recovered"
    assert capped_attempts == 2
    assert sleep_delays == [pytest.approx(10.0)]
