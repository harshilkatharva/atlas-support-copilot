"""Execution budget guards and telemetry for step, token, and wall-clock caps (A2)."""

from __future__ import annotations

import logging
import time
from typing import Literal

from agent.models import AgentState, AgentStepTrace
from core.config import get_settings
from gateway.observability import ObservabilityEvent, get_logger, safe_log

_logger = get_logger("atlas.agent.guards")


class ExecutionBudgetGuard:
    """Enforces per-request step, token, and wall-clock bounds on agent execution."""

    def __init__(
        self,
        *,
        max_steps: int | None = None,
        max_tokens_per_request: int | None = None,
        max_wall_clock_seconds: float | None = None,
    ) -> None:
        settings = get_settings()
        self.max_steps = settings.max_agent_steps if max_steps is None else max_steps
        self.max_tokens_per_request = (
            settings.max_tokens_per_request
            if max_tokens_per_request is None
            else max_tokens_per_request
        )
        self.max_wall_clock_seconds = (
            settings.max_wall_clock_seconds
            if max_wall_clock_seconds is None
            else max_wall_clock_seconds
        )

    def check_cap(
        self,
        state: AgentState,
        run_start: float,
        *,
        pending_steps: int = 1,
    ) -> Literal["steps", "tokens", "wall_clock"] | None:
        """Return exceeded cap name using precedence `tokens -> wall_clock -> steps`, else `None`."""
        if state.tokens_used >= self.max_tokens_per_request:
            return "tokens"
        if (time.monotonic() - run_start) >= self.max_wall_clock_seconds:
            return "wall_clock"
        if state.step_count + pending_steps > self.max_steps:
            return "steps"
        return None

    def can_partial_synthesize(
        self,
        state: AgentState,
        reason: Literal["steps", "tokens", "wall_clock"],
        run_start: float,
    ) -> bool:
        """Return True when a step-capped run still has token/time headroom and gathered evidence."""
        return (
            reason == "steps"
            and state.tokens_used < self.max_tokens_per_request
            and (time.monotonic() - run_start) < self.max_wall_clock_seconds
            and bool(state.retrieved_results or state.tool_outputs)
        )

    def record_cap_exceeded(
        self,
        state: AgentState,
        reason: Literal["steps", "tokens", "wall_clock"],
        run_start: float,
    ) -> None:
        """Mark state as `cap_exceeded`, append a `CAP_EXCEEDED` trace, and emit structured logs."""
        state.status = "cap_exceeded"
        state.cap_exceeded_reason = reason
        state.traces.append(
            AgentStepTrace(
                step_number=state.step_count + 1,
                state="CAP_EXCEEDED",
                action="halt",
                detail=f"Execution stopped because {reason} cap was reached.",
                tokens_used=state.tokens_used,
                success=False,
            )
        )
        cap_event = (
            ObservabilityEvent.AGENT_TIMEOUT
            if reason == "wall_clock"
            else ObservabilityEvent.AGENT_CAP_EXCEEDED
        )
        safe_log(
            _logger,
            logging.WARNING,
            f"Agent execution halted due to {reason} cap.",
            event=cap_event,
            request_id=state.request_id,
            tenant_id=state.tenant_id,
            session_id=state.session_id,
            cap_type=reason,
            step_count=state.step_count,
            tokens_used=state.tokens_used,
            latency_ms=round((time.monotonic() - run_start) * 1000, 2),
        )


__all__ = ["ExecutionBudgetGuard"]
