"""Failure-threshold circuit breaker protecting primary LLM provider calls."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any, Literal

from core.config import get_settings

CircuitState = Literal["closed", "open", "half_open"]


class CircuitBreaker:
    """Tracks consecutive provider failures and opens to short-circuit degraded upstreams."""

    def __init__(
        self,
        *,
        failure_threshold: int | None = None,
        recovery_timeout_seconds: float | None = None,
        time_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        settings = get_settings()
        self.failure_threshold = max(
            1,
            int(
                failure_threshold
                if failure_threshold is not None
                else settings.circuit_breaker_failure_threshold
            ),
        )
        self.recovery_timeout_seconds = max(
            0.0,
            float(
                recovery_timeout_seconds
                if recovery_timeout_seconds is not None
                else settings.circuit_breaker_recovery_seconds
            ),
        )
        self._time_fn = time_fn
        self._state: CircuitState = "closed"
        self._failure_count = 0
        self._opened_at: float | None = None

    def _refresh_state(self) -> CircuitState:
        if self._state == "open" and self._opened_at is not None:
            elapsed = self._time_fn() - self._opened_at
            if elapsed >= self.recovery_timeout_seconds:
                self._state = "half_open"
        return self._state

    @property
    def state(self) -> str:
        """Current circuit state (`closed`, `open`, or `half_open`)."""
        return self._refresh_state()

    def allow_request(self) -> bool:
        """Return True when the primary provider may be called."""
        return self._refresh_state() in {"closed", "half_open"}

    def record_success(self) -> None:
        """Reset failure counters and close the circuit after a healthy response."""
        self._failure_count = 0
        self._opened_at = None
        self._state = "closed"

    def record_failure(self) -> None:
        """Increment failure count and transition to `open` when threshold is met."""
        current = self._refresh_state()
        if current == "half_open":
            self._state = "open"
            self._opened_at = self._time_fn()
            self._failure_count = self.failure_threshold
            return

        self._failure_count += 1
        if self._failure_count >= self.failure_threshold:
            self._state = "open"
            self._opened_at = self._time_fn()

    def snapshot(self) -> dict[str, Any]:
        """Return an inspectable diagnostics dictionary of breaker state."""
        return {
            "state": self.state,
            "failure_count": self._failure_count,
            "failure_threshold": self.failure_threshold,
            "recovery_timeout_seconds": self.recovery_timeout_seconds,
        }


__all__ = ["CircuitBreaker", "CircuitState"]
