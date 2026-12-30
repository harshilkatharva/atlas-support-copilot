"""Blind unit tests for agent.executor (StepExecutor)."""

from __future__ import annotations

from agent import StepExecutor as ExportedStepExecutor
from agent.executor import StepExecutor
from agent.models import AgentState, PendingApprovalAction, PlanStep
from tests.unit.agent.conftest import make_mcp_client, make_retrieval_service, make_sample_chunk


def _make_state(tenant_id: str = "acme") -> AgentState:
    return AgentState(
        request_id="req-exec-1",
        tenant_id=tenant_id,
        session_id="exec-sess",
        query="Check TKT-1001",
    )


def test_build_step_batches_groups_consecutive_reads_only() -> None:
    """build_step_batches groups consecutive read steps with matching non-None parallel_group."""
    assert ExportedStepExecutor is StepExecutor
    steps = [
        PlanStep(step_id=1, action="retrieve_kb", kb_query="q1", parallel_group=1),
        PlanStep(
            step_id=2,
            action="call_mcp_tool",
            tool_name="get_ticket",
            tool_args={"tenant_id": "acme", "ticket_id": "TKT-1001"},
            parallel_group=1,
        ),
        PlanStep(
            step_id=3,
            action="call_mcp_tool",
            tool_name="get_order_status",
            tool_args={"tenant_id": "acme", "order_id": "ORD-1042"},
            parallel_group=2,
        ),
        PlanStep(
            step_id=4,
            action="request_approval",
            tool_name="draft_refund",
            tool_args={
                "tenant_id": "acme",
                "order_id": "ORD-1042",
                "amount_usd": 10.0,
                "reason": "ok",
            },
            parallel_group=2,
        ),
        PlanStep(step_id=5, action="retrieve_kb", kb_query="q2", parallel_group=None),
        PlanStep(step_id=6, action="ask_user", question="Order ID?", parallel_group=3),
        PlanStep(step_id=7, action="synthesize", parallel_group=3),
    ]
    assert [[s.step_id for s in b] for b in StepExecutor.build_step_batches(steps)] == [
        [1, 2],
        [3],
        [4],
        [5],
        [6],
        [7],
    ]


async def test_execute_retrieve_kb_deduplicates_chunks_and_tracks_queries() -> None:
    """execute_retrieve_kb deduplicates chunk_id across searches and updates seen_kb_queries/step_count."""
    retrieval, _ = make_retrieval_service([make_sample_chunk()])
    mcp_client, _ = make_mcp_client()
    executor = StepExecutor(retrieval_service=retrieval, mcp_client=mcp_client)
    state = _make_state()

    await executor.execute_retrieve_kb(state, "refund window")
    await executor.execute_retrieve_kb(state, "compute hours")

    assert [c.chunk_id for c in state.retrieved_results] == ["acme-c1"]
    assert "refund window" in state.seen_kb_queries
    assert "compute hours" in state.seen_kb_queries
    assert state.step_count == 2
    assert all(t.state == "ACT" and t.success for t in state.traces)


async def test_execute_tool_call_validates_dedups_gates_and_handles_errors() -> None:
    """execute_tool_call handles validation, deduplication, approval gate, and ToolExecutionError."""
    retrieval, _ = make_retrieval_service([make_sample_chunk()])
    mcp_client, counting = make_mcp_client()
    executor = StepExecutor(retrieval_service=retrieval, mcp_client=mcp_client)
    state = _make_state("acme")

    # Malformed arg -> validation_failed=True, ERROR trace, 0 HTTP calls.
    assert (
        await executor.execute_tool_call(
            state, "call_mcp_tool", "get_order_status", {"tenant_id": "acme", "order_id": "../etc"}
        )
        is None
    )
    assert state.validation_failed is True
    assert counting.requests == []
    assert state.traces[-1].state == "ERROR"

    # get_ticket returns linked order_id; auto_hydrate_order fetches once and deduplicates.
    assert (
        await executor.execute_tool_call(
            state, "call_mcp_tool", "get_ticket", {"tenant_id": "acme", "ticket_id": "TKT-1001"}
        )
        == "ORD-1042"
    )
    await executor.auto_hydrate_order(state, "ORD-1042")
    await executor.auto_hydrate_order(state, "ORD-1042")
    assert (
        await executor.execute_tool_call(
            state,
            "call_mcp_tool",
            "get_order_status",
            {"tenant_id": "acme", "order_id": "ORD-1042"},
        )
        is None
    )
    assert counting.requests.count(("GET", "/orders/ORD-1042")) == 1

    # Cross-tenant ToolExecutionError (403) caught cleanly.
    globex_state = _make_state("globex")
    assert (
        await executor.execute_tool_call(
            globex_state,
            "call_mcp_tool",
            "get_order_status",
            {"tenant_id": "globex", "order_id": "ORD-1042"},
        )
        is None
    )
    assert globex_state.traces[-1].success is False

    # State-changing draft_refund routes to APPROVAL_GATE without calling POST /refunds/draft.
    gate_state = _make_state("acme")
    await executor.execute_tool_call(
        gate_state,
        "request_approval",
        "draft_refund",
        {
            "tenant_id": "acme",
            "order_id": "ORD-1042",
            "amount_usd": 299.0,
            "reason": "Eligible refund",
        },
    )
    assert gate_state.status == "awaiting_approval"
    assert isinstance(gate_state.pending_action, PendingApprovalAction)
    assert gate_state.traces[-1].state == "APPROVAL_GATE"
    assert all(path != "/refunds/draft" for _, path in counting.requests)


async def test_execute_batch_runs_concurrently_and_returns_unique_linked_orders() -> None:
    """execute_batch runs parallel read steps via asyncio.gather and deduplicates linked order_ids."""
    retrieval, store = make_retrieval_service([make_sample_chunk()], delay_seconds=0.10)
    mcp_client, counting = make_mcp_client(ticket_delay_seconds=0.10)
    executor = StepExecutor(retrieval_service=retrieval, mcp_client=mcp_client)
    state = _make_state("acme")
    batch = [
        PlanStep(step_id=1, action="retrieve_kb", kb_query="refund", parallel_group=1),
        PlanStep(
            step_id=2,
            action="call_mcp_tool",
            tool_name="get_ticket",
            tool_args={"tenant_id": "acme", "ticket_id": "TKT-1001"},
            parallel_group=1,
        ),
    ]

    linked_orders = await executor.execute_batch(state, batch)

    assert store.search_windows and counting.ticket_windows
    kb_start, kb_end = store.search_windows[0]
    tkt_start, tkt_end = counting.ticket_windows[0]
    assert max(kb_start, tkt_start) < min(kb_end, tkt_end)
    assert linked_orders == ["ORD-1042"]
    assert state.step_count == 2
    assert ("GET", "/tickets/TKT-1001") in counting.requests
