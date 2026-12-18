"""Blind specification tests for Option 1 FastAPI agent chat & approval decision routes."""

from __future__ import annotations

from typing import Any

import httpx
from pydantic import BaseModel

from agent import AgentRuntime, EvidenceReflector, NextStepDecision, ReflectionVerdict
from agent.approvals import ApprovalService, InMemoryApprovalStore
from agent.models import ExecutionPlan, PlanStep
from app.dependencies import RuntimeOverrides
from app.main import create_app
from app.schemas import ChatRequest
from app.sse_client import parse_sse_lines
from gateway.llm.manager import LLMProviderManager
from gateway.llm.models import ChatMessage, LLMResponse, LLMUsage
from memory.in_memory_store import InMemorySessionStore
from memory.manager import SessionMemoryManager
from rag.models import GroundedAnswerOutput
from tests.unit.agent.conftest import (
    DummyLLMProvider,
    make_mcp_client,
    make_retrieval_service,
    make_sample_chunk,
)


class _AgentRouteLLM(LLMProviderManager):
    """Scripted LLM driving ExecutionPlan, NextStepDecision, GroundedAnswerOutput, and ReflectionVerdict."""

    def __init__(self) -> None:
        super().__init__(provider=DummyLLMProvider())

    async def complete(
        self,
        messages: list[ChatMessage],
        *,
        response_schema: type[BaseModel] | None = None,
        **_: Any,
    ) -> LLMResponse:
        del messages
        if response_schema is ExecutionPlan:
            parsed: BaseModel = ExecutionPlan(
                intent="refund_workflow",
                steps=[
                    PlanStep(step_id=1, action="retrieve_kb", kb_query="refund"),
                    PlanStep(
                        step_id=2,
                        action="call_mcp_tool",
                        tool_name="get_ticket",
                        tool_args={"tenant_id": "acme", "ticket_id": "TKT-1001"},
                    ),
                    PlanStep(
                        step_id=3,
                        action="request_approval",
                        tool_name="draft_refund",
                        tool_args={
                            "tenant_id": "acme",
                            "order_id": "ORD-1042",
                            "amount_usd": 299.0,
                            "reason": "Accidental upgrade within 14-day window",
                        },
                    ),
                    PlanStep(step_id=4, action="synthesize"),
                ],
            )
        elif response_schema is NextStepDecision:
            parsed = NextStepDecision(action="done", rationale="Proceed to approval pause")
        elif response_schema is ReflectionVerdict:
            parsed = ReflectionVerdict(passed=True)
        else:
            parsed = GroundedAnswerOutput(
                answer="Order ORD-1042 qualifies under 14-day policy; refund is pending human review.",
                sufficient_context=True,
                cited_chunk_ids=["acme-c1"],
            )
        return LLMResponse(
            content=parsed.model_dump_json(),
            model="gemini-3.5-flash-lite",
            provider="google",
            usage=LLMUsage(prompt_tokens=60, completion_tokens=20, total_tokens=80),
            latency_ms=2.0,
            parsed=parsed,
        )


def _build_agent_test_app() -> tuple[Any, list[tuple[str, str]]]:
    memory = SessionMemoryManager(store=InMemorySessionStore())
    retrieval, _ = make_retrieval_service([make_sample_chunk()])
    llm = _AgentRouteLLM()
    mcp_client, counting = make_mcp_client()
    approval_store = InMemoryApprovalStore()
    approval_service = ApprovalService(
        store=approval_store, mcp_client=mcp_client, memory_manager=memory
    )
    runtime = AgentRuntime(
        retrieval_service=retrieval,
        mcp_client=mcp_client,
        llm_service=llm,
        memory_manager=memory,
        reflector=EvidenceReflector(llm_service=llm),
    )
    overrides = RuntimeOverrides(
        memory_manager=memory,
        retrieval_service=retrieval,
        llm_service=llm,
        mcp_client=mcp_client,
        approval_store=approval_store,
        approval_service=approval_service,
        agent_runtime=runtime,
    )
    return create_app(overrides=overrides), counting.requests


async def test_agent_chat_approve_conflict_and_cross_tenant_404() -> None:
    """POST /chat (mode=agent) pauses for approval; decision endpoint enforces 404/409/200 & pins."""
    assert ChatRequest(query="Hi", session_id="s1").mode == "rag"
    app, requests = _build_agent_test_app()

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        chat = await client.post(
            "/chat",
            headers={"X-Tenant-ID": "acme"},
            json={"query": "Refund TKT-1001", "session_id": "s-app-1", "mode": "agent"},
        )
        assert chat.status_code == 200
        body = chat.json()
        assert body["status"] == "awaiting_approval"
        assert body["plan"]["intent"] == "refund_workflow" and body["traces"]
        assert body["reflection"] is not None
        pending = body["pending_action"]
        approval_id = pending["approval_id"]
        assert approval_id and pending["resume_endpoint"] == f"/approvals/{approval_id}/decision"
        assert all(path != "/refunds/draft" for _, path in requests)

        foreign = await client.post(
            f"/approvals/{approval_id}/decision",
            headers={"X-Tenant-ID": "globex"},
            json={"decision": "approve", "reviewer_id": "evil", "description": "Steal"},
        )
        assert foreign.status_code == 404

        approved = await client.post(
            f"/approvals/{approval_id}/decision",
            headers={"X-Tenant-ID": "acme"},
            json={"decision": "approve", "reviewer_id": "rev-1", "description": "Verified SLA"},
        )
        assert approved.status_code == 200
        dec = approved.json()
        assert dec["status"] == "completed" and dec["decision"] == "approved" and dec["draft_id"]

        dup = await client.post(
            f"/approvals/{approval_id}/decision",
            headers={"X-Tenant-ID": "acme"},
            json={"decision": "approve", "reviewer_id": "rev-1", "description": "Again"},
        )
        assert dup.status_code == 409
        assert sum(1 for _, path in requests if path == "/refunds/draft") == 1

        history = await client.get("/sessions/s-app-1", headers={"X-Tenant-ID": "acme"})
        assert history.status_code == 200
        msgs = history.json()["messages"]
        assert any(m["pinned"] and "Verified SLA" in m["content"] for m in msgs)


async def test_agent_chat_reject_and_sse_streaming_events() -> None:
    """POST /chat stream=true emits plan/tool_call/token/approval_required/done; reject skips draft_refund."""
    app, requests = _build_agent_test_app()

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        async with client.stream(
            "POST",
            "/chat",
            headers={"X-Tenant-ID": "acme"},
            json={
                "query": "Refund TKT-1001",
                "session_id": "s-sse-appr",
                "mode": "agent",
                "stream": True,
            },
        ) as resp:
            assert resp.status_code == 200
            lines = [line async for line in resp.aiter_lines()]

        events: list[tuple[str, Any]] = []
        for item in parse_sse_lines(lines):
            if isinstance(item, tuple):
                events.append((str(item[0]), item[1]))
            elif isinstance(item, dict):
                events.append((str(item.get("event", "")), item.get("data", {})))
            else:
                events.append((str(getattr(item, "event", "")), getattr(item, "data", {})))
        names = [name for name, _ in events]
        for expected in ("plan", "tool_call", "token", "approval_required", "done"):
            assert expected in names

        appr_payload = next(data for name, data in events if name == "approval_required")
        assert isinstance(appr_payload, dict)
        approval_id = appr_payload["approval_id"]
        done_payload = next(data for name, data in events if name == "done")
        assert isinstance(done_payload, dict)
        assert done_payload["status"] == "awaiting_approval"

        rej = await client.post(
            f"/approvals/{approval_id}/decision",
            headers={"X-Tenant-ID": "acme"},
            json={"decision": "reject", "reviewer_id": "rev-2", "comment": "Policy exceeded"},
        )
        assert rej.status_code == 200
        rej_body = rej.json()
        assert rej_body["status"] == "rejected" and rej_body["draft_id"] is None
        assert all(path != "/refunds/draft" for _, path in requests)

        history = await client.get("/sessions/s-sse-appr", headers={"X-Tenant-ID": "acme"})
        assert history.status_code == 200
        assert any(
            m["pinned"] and "rejected" in m["content"].lower() and "Policy exceeded" in m["content"]
            for m in history.json()["messages"]
        )
