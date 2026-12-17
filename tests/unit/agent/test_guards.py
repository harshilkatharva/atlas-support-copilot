"""Blind unit tests for agent.guards (ExecutionBudgetGuard)."""

from __future__ import annotations

import logging
import time
from typing import Literal

import pytest

from agent import ExecutionBudgetGuard as ExportedExecutionBudgetGuard
from agent.guards import ExecutionBudgetGuard
from agent.models import AgentState
from gateway.observability import ObservabilityEvent
from tests.unit.agent.conftest import make_sample_chunk


def _make_state(
    *, step_count: int = 0, tokens_used: int = 0, with_evidence: bool = False
) -> AgentState:
    return AgentState(
        request_id="req-guard-1",
        tenant_id="acme",
        session_id="guard-sess",
        query="Check refund",
        step_count=step_count,
        tokens_used=tokens_used,
        retrieved_results=[make_sample_chunk()] if with_evidence else [],
    )


def test_execution_budget_guard_precedence_and_pending_steps() -> None:
    """check_cap enforces precedence tokens -> wall_clock -> steps and checks pending_steps."""
    assert ExportedExecutionBudgetGuard is ExecutionBudgetGuard
    guard = ExecutionBudgetGuard(
        max_steps=3, max_tokens_per_request=500, max_wall_clock_seconds=1.0
    )
    now = time.monotonic()

    assert guard.check_cap(_make_state(step_count=2, tokens_used=499), now, pending_steps=1) is None
    assert (
        guard.check_cap(_make_state(step_count=2, tokens_used=100), now, pending_steps=2) == "steps"
    )
    assert (
        guard.check_cap(_make_state(step_count=5, tokens_used=100), now - 2.0, pending_steps=1)
        == "wall_clock"
    )
    assert (
        guard.check_cap(_make_state(step_count=5, tokens_used=500), now - 2.0, pending_steps=1)
        == "tokens"
    )


def test_can_partial_synthesize_conditions() -> None:
    """can_partial_synthesize is True only on steps cap with remaining token/time budget and evidence."""
    guard = ExecutionBudgetGuard(
        max_steps=2, max_tokens_per_request=500, max_wall_clock_seconds=5.0
    )
    now = time.monotonic()

    state_kb = _make_state(step_count=2, tokens_used=200, with_evidence=True)
    assert guard.can_partial_synthesize(state_kb, "steps", now) is True
    assert guard.can_partial_synthesize(state_kb, "tokens", now) is False
    assert guard.can_partial_synthesize(state_kb, "wall_clock", now) is False

    state_tool = _make_state(step_count=2, tokens_used=200, with_evidence=False)
    state_tool.tool_outputs.append({"tool": "get_order_status", "data": {"order_id": "ORD-1"}})
    assert guard.can_partial_synthesize(state_tool, "steps", now) is True

    assert (
        guard.can_partial_synthesize(_make_state(step_count=2, tokens_used=200), "steps", now)
        is False
    )
    assert (
        guard.can_partial_synthesize(
            _make_state(step_count=2, tokens_used=500, with_evidence=True), "steps", now
        )
        is False
    )
    assert guard.can_partial_synthesize(state_kb, "steps", now - 6.0) is False


@pytest.mark.parametrize(
    ("reason", "expected_event"),
    [
        ("steps", ObservabilityEvent.AGENT_CAP_EXCEEDED),
        ("tokens", ObservabilityEvent.AGENT_CAP_EXCEEDED),
        ("wall_clock", ObservabilityEvent.AGENT_TIMEOUT),
    ],
)
def test_record_cap_exceeded_mutates_state_and_logs_event(
    caplog: pytest.LogCaptureFixture,
    reason: Literal["steps", "tokens", "wall_clock"],
    expected_event: ObservabilityEvent,
) -> None:
    """record_cap_exceeded sets status, cap_exceeded_reason, CAP_EXCEEDED trace, and logs event."""
    guard = ExecutionBudgetGuard(
        max_steps=2, max_tokens_per_request=500, max_wall_clock_seconds=5.0
    )
    state = _make_state(step_count=2, tokens_used=300)

    with caplog.at_level(logging.WARNING):
        guard.record_cap_exceeded(state, reason, time.monotonic())

    assert state.status == "cap_exceeded"
    assert state.cap_exceeded_reason == reason
    assert len(state.traces) == 1
    assert state.traces[0].state == "CAP_EXCEEDED"
    assert state.traces[0].success is False
    assert any(
        getattr(rec, "event", None) in {expected_event, expected_event.value}
        for rec in caplog.records
    )
