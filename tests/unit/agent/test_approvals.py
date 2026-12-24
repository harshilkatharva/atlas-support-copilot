"""Blind unit tests for human approval pause/resume & atomic idempotency (agent.approvals)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from agent.approvals import (
    ApprovalDecisionRequest,
    ApprovalDecisionResponse,
    ApprovalRecord,
    ApprovalService,
    ApprovalStoreProtocol,
    InMemoryApprovalStore,
    PostgresApprovalStore,
)
from gateway.exceptions import (
    AgentError,
    ApprovalConflictError,
    ApprovalError,
    ApprovalNotFoundError,
    ToolTimeoutError,
    ToolValidationError,
)
from memory.in_memory_store import InMemorySessionStore
from memory.manager import SessionMemoryManager
from tests.unit.agent.conftest import make_mcp_client


def test_approval_schemas_exceptions_and_comment_alias() -> None:
    """Approval exceptions inherit from AgentError; ApprovalDecisionRequest supports comment alias."""
    assert issubclass(ApprovalError, AgentError)
    assert issubclass(ApprovalNotFoundError, ApprovalError)
    assert issubclass(ApprovalConflictError, ApprovalError)
    assert ApprovalNotFoundError("missing").retryable is False
    assert ApprovalConflictError("conflict").retryable is False
    assert isinstance(InMemoryApprovalStore(), ApprovalStoreProtocol)
    assert PostgresApprovalStore is not None

    by_desc = ApprovalDecisionRequest(
        decision="approve", reviewer_id="rev-1", description="Verified SLA credit"
    )
    by_alias = ApprovalDecisionRequest.model_validate(
        {"decision": "reject", "reviewer_id": "rev-2", "comment": "Exceeds compute cap"}
    )
    assert by_desc.description == "Verified SLA credit"
    assert by_alias.description == "Exceeds compute cap"


async def test_approval_checkpoint_approve_idempotency_tenant_isolation_and_compaction() -> None:
    """Checkpoint validates args, enforces tenant isolation & atomic conflict, and pins decision."""
    store = InMemoryApprovalStore()
    mcp_client, counting = make_mcp_client()
    memory = SessionMemoryManager(store=InMemorySessionStore(), max_messages=3)
    svc = ApprovalService(store=store, mcp_client=mcp_client, memory_manager=memory)

    with pytest.raises(ToolValidationError):
        await svc.create_checkpoint(
            tenant_id="acme",
            session_id="app-s1",
            request_id="req-bad",
            tool_args={
                "tenant_id": "acme",
                "order_id": "ORD-1042",
                "amount_usd": -5.0,
                "reason": "Bad",
            },
        )

    rec = await svc.create_checkpoint(
        tenant_id="acme",
        session_id="app-s1",
        request_id="req-ok",
        tool_args={
            "tenant_id": "acme",
            "order_id": "ORD-1042",
            "amount_usd": 299.0,
            "reason": "Accidental Pro Monthly upgrade within 14 days",
        },
        agent_state={"step_count": 3},
    )
    assert isinstance(rec, ApprovalRecord) and rec.status == "pending"
    assert rec.tool_name == "draft_refund"

    with pytest.raises(ApprovalNotFoundError):
        await svc.decide(
            tenant_id="globex",
            approval_id=rec.approval_id,
            decision="approve",
            reviewer_id="evil",
            description="Cross-tenant",
        )
    with pytest.raises(ApprovalNotFoundError):
        await svc.decide(
            tenant_id="acme",
            approval_id="appr-does-not-exist",
            decision="approve",
            reviewer_id="rev-1",
            description="Unknown",
        )
    assert counting.requests == []

    decision = await svc.decide(
        tenant_id="acme",
        approval_id=rec.approval_id,
        decision="approve",
        reviewer_id="rev-1",
        description="Verified SLA window and paid order",
    )
    assert isinstance(decision, ApprovalDecisionResponse)
    assert decision.status == "completed" and decision.decision == "approved"
    assert decision.draft_id and len(counting.requests) == 1
    assert counting.requests[0] == ("POST", "/refunds/draft")

    with pytest.raises(ApprovalConflictError):
        await svc.decide(
            tenant_id="acme",
            approval_id=rec.approval_id,
            decision="approve",
            reviewer_id="rev-1",
            description="Duplicate click",
        )
    assert len(counting.requests) == 1

    # Add extra unpinned turns to trigger compaction (> 3 messages) and confirm pinned decision stays.
    for idx in range(3):
        await memory.add_turn(
            "acme", "app-s1", user_query=f"Followup {idx}", assistant_answer=f"Answer {idx}"
        )
    ctx = await memory.get_context("acme", "app-s1")
    pinned = [m for m in ctx.messages if m.pinned]
    assert pinned and any(
        "approved" in m.content.lower()
        and "Verified SLA window and paid order" in m.content
        and str(decision.draft_id) in m.content
        for m in pinned
    )


async def test_approval_reject_skips_draft_refund_and_concurrent_decide_is_atomic() -> None:
    """Reject skips draft_refund and pins rejection; concurrent approvals allow only one winner."""
    store = InMemoryApprovalStore()
    mcp_client, counting = make_mcp_client()
    memory = SessionMemoryManager(store=InMemorySessionStore())
    svc = ApprovalService(store=store, mcp_client=mcp_client, memory_manager=memory)

    rec_rej = await svc.create_checkpoint(
        tenant_id="acme",
        session_id="app-rej",
        request_id="req-rej",
        tool_args={
            "tenant_id": "acme",
            "order_id": "ORD-1042",
            "amount_usd": 299.0,
            "reason": "Customer requested refund",
        },
    )
    rej = await svc.decide(
        tenant_id="acme",
        approval_id=rec_rej.approval_id,
        decision="reject",
        reviewer_id="rev-2",
        description="Compute usage exceeded policy threshold",
    )
    assert rej.status == "rejected" and rej.decision == "rejected" and rej.draft_id is None
    assert counting.requests == []
    ctx = await memory.get_context("acme", "app-rej")
    assert any(
        m.pinned
        and "rejected" in m.content.lower()
        and "Compute usage exceeded policy threshold" in m.content
        for m in ctx.messages
    )

    rec_race = await svc.create_checkpoint(
        tenant_id="acme",
        session_id="app-race",
        request_id="req-race",
        tool_args={
            "tenant_id": "acme",
            "order_id": "ORD-1042",
            "amount_usd": 100.0,
            "reason": "Concurrent approval race test",
        },
    )
    outcomes = await asyncio.gather(
        svc.decide(
            tenant_id="acme",
            approval_id=rec_race.approval_id,
            decision="approve",
            reviewer_id="rev-a",
            description="First click",
        ),
        svc.decide(
            tenant_id="acme",
            approval_id=rec_race.approval_id,
            decision="approve",
            reviewer_id="rev-b",
            description="Second click",
        ),
        return_exceptions=True,
    )
    successes = [o for o in outcomes if isinstance(o, ApprovalDecisionResponse)]
    conflicts = [o for o in outcomes if isinstance(o, ApprovalConflictError)]
    assert len(successes) == 1 and len(conflicts) == 1
    assert len(counting.requests) == 1


async def test_approval_recovers_after_transient_draft_refund_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Transient draft_refund failure marks execution_failed, skips pinning, and allows retry."""
    store = InMemoryApprovalStore()
    mcp_client, counting = make_mcp_client()
    memory = SessionMemoryManager(store=InMemorySessionStore())
    svc = ApprovalService(store=store, mcp_client=mcp_client, memory_manager=memory)

    real_call_tool = mcp_client.call_tool
    draft_attempts = 0

    async def _flaky_call_tool(tool_name: str, *args: Any, **kwargs: Any) -> Any:
        nonlocal draft_attempts
        if tool_name == "draft_refund":
            draft_attempts += 1
            if draft_attempts == 1:
                raise ToolTimeoutError(
                    "Transient timeout calling draft_refund", tool_name="draft_refund"
                )
        return await real_call_tool(tool_name, *args, **kwargs)

    monkeypatch.setattr(mcp_client, "call_tool", _flaky_call_tool)

    rec = await svc.create_checkpoint(
        tenant_id="acme",
        session_id="app-recover",
        request_id="req-recover",
        tool_args={
            "tenant_id": "acme",
            "order_id": "ORD-1042",
            "amount_usd": 299.0,
            "reason": "Accidental Pro Monthly upgrade within 14 days",
        },
        agent_state={"step_count": 3},
    )

    with pytest.raises(ToolTimeoutError):
        await svc.decide(
            tenant_id="acme",
            approval_id=rec.approval_id,
            decision="approve",
            reviewer_id="rev-1",
            description="Verified SLA window",
        )

    # No false approval decision may be pinned on failed tool execution.
    ctx_failed = await memory.get_context("acme", "app-recover")
    assert not any(m.pinned for m in ctx_failed.messages)
    assert not any("approved" in m.content.lower() for m in ctx_failed.messages)

    pending = await svc.list_pending("acme")
    assert len(pending) == 1
    assert pending[0].approval_id == rec.approval_id
    assert pending[0].status == "execution_failed"

    # Retrying approval succeeds once, sets completed, produces draft_id, and pins once.
    res = await svc.decide(
        tenant_id="acme",
        approval_id=rec.approval_id,
        decision="approve",
        reviewer_id="rev-1",
        description="Verified SLA window",
    )
    assert isinstance(res, ApprovalDecisionResponse)
    assert res.status == "completed"
    assert res.decision == "approved"
    assert res.draft_id
    assert len(counting.requests) == 1
    assert counting.requests[0] == ("POST", "/refunds/draft")
    assert await svc.list_pending("acme") == []

    ctx_done = await memory.get_context("acme", "app-recover")
    pinned = [m for m in ctx_done.messages if m.pinned]
    assert len(pinned) == 1
    assert "approved" in pinned[0].content.lower()
    assert str(res.draft_id) in pinned[0].content
    assert "Verified SLA window" in pinned[0].content
