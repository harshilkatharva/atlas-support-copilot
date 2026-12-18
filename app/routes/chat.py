"""Grounded RAG and agentic chat route supporting JSON and SSE (`POST /chat`)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse

from agent import AgentRunResult, AgentRuntime
from agent.approvals import ApprovalService
from rag.service import RAGChatService

from ..auth import TenantContext, resolve_tenant_context, verify_body_tenant
from ..dependencies import ensure_initialized
from ..schemas import ChatRequest, ChatResponse

router = APIRouter()
_TOOL_TRACE_ACTIONS = frozenset({"retrieve_kb", "call_mcp_tool", "request_approval"})


def format_sse_event(event: str, data: Any) -> str:
    """Serialize an event name and JSON/text payload into Server-Sent Events wire format."""
    payload = data if isinstance(data, str) else json.dumps(data)
    return f"event: {event}\ndata: {payload}\n\n"


def _dump_if_model(value: Any) -> Any:
    return value.model_dump(mode="json") if hasattr(value, "model_dump") else value


async def _run_agent_turn(
    request: Request,
    *,
    target_tenant: str,
    body: ChatRequest,
    request_id: str,
) -> ChatResponse:
    agent_runtime: AgentRuntime | None = getattr(request.app.state, "agent_runtime", None)
    if agent_runtime is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Agent runtime is not initialized.",
        )

    result: AgentRunResult = await agent_runtime.run(
        request_id=request_id,
        tenant_id=target_tenant,
        session_id=body.session_id,
        query=body.query,
        top_k=body.top_k,
        search_mode=body.search_mode,
        include_superseded=body.include_superseded,
    )

    pending_action = result.pending_action
    if result.status == "awaiting_approval" and pending_action is not None:
        approval_service: ApprovalService | None = getattr(
            request.app.state, "approval_service", None
        )
        if approval_service is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Approval service is not initialized.",
            )
        checkpoint = await approval_service.create_checkpoint(
            tenant_id=target_tenant,
            session_id=body.session_id,
            request_id=request_id,
            tool_args=pending_action.tool_args,
            agent_state={
                "step_count": result.step_count,
                "tokens_used": result.tokens_used,
            },
        )
        pending_action = pending_action.model_copy(
            update={
                "approval_id": checkpoint.approval_id,
                "resume_endpoint": f"/approvals/{checkpoint.approval_id}/decision",
            }
        )

    return ChatResponse(
        request_id=result.request_id,
        tenant_id=result.tenant_id,
        session_id=result.session_id,
        answer=result.answer,
        citations=result.citations,
        abstained=result.abstained,
        status=result.status,
        cap_exceeded_reason=result.cap_exceeded_reason,
        plan=_dump_if_model(result.plan),
        pending_action=_dump_if_model(pending_action),
        traces=[_dump_if_model(t) for t in result.traces],
        reflection=_dump_if_model(result.reflection),
        step_count=result.step_count,
        tokens_used=result.tokens_used,
        cost_usd=result.cost_usd,
        session_summary=result.session_summary,
        compacted=result.compacted,
        session_compacted=result.compacted,
        degraded_to_sparse=result.degraded_to_sparse,
        user_pinned=result.user_pinned,
        pin_reason=result.pin_reason,
        latency_ms=result.latency_ms,
    )


async def _stream_agent_events(
    request: Request,
    *,
    target_tenant: str,
    body: ChatRequest,
    request_id: str,
) -> AsyncIterator[str]:
    try:
        response = await _run_agent_turn(
            request,
            target_tenant=target_tenant,
            body=body,
            request_id=request_id,
        )
    except Exception as exc:
        yield format_sse_event("error", {"detail": str(exc)})
        return

    if response.plan is not None:
        yield format_sse_event("plan", _dump_if_model(response.plan))

    for trace in response.traces:
        trace_dict = _dump_if_model(trace)
        if isinstance(trace_dict, dict) and (
            trace_dict.get("tool_name") or trace_dict.get("action") in _TOOL_TRACE_ACTIONS
        ):
            yield format_sse_event("tool_call", trace_dict)

    if response.answer:
        yield format_sse_event("token", {"delta": response.answer})

    if response.status == "awaiting_approval" and response.pending_action is not None:
        yield format_sse_event("approval_required", _dump_if_model(response.pending_action))

    yield format_sse_event("done", response.model_dump(mode="json"))


@router.post("/chat", response_model=ChatResponse)
async def chat(
    body: ChatRequest,
    request: Request,
    ctx: Annotated[TenantContext, Depends(resolve_tenant_context)],
    _: Annotated[None, Depends(ensure_initialized)],
) -> Any:
    """Execute tenant-scoped RAG (`mode='rag'`) or agent (`mode='agent'`) chat."""
    target_tenant = verify_body_tenant(ctx, body.tenant_id)

    if body.mode == "agent":
        if not body.stream:
            return await _run_agent_turn(
                request,
                target_tenant=target_tenant,
                body=body,
                request_id=ctx.request_id,
            )
        return StreamingResponse(
            _stream_agent_events(
                request,
                target_tenant=target_tenant,
                body=body,
                request_id=ctx.request_id,
            ),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    rag_service: RAGChatService | None = getattr(request.app.state, "rag_service", None)
    if rag_service is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="RAG service is not initialized.",
        )

    if not body.stream:
        return await rag_service.answer(
            tenant_id=target_tenant,
            session_id=body.session_id,
            query=body.query,
            request_id=ctx.request_id,
            top_k=body.top_k,
            search_mode=body.search_mode,
            include_superseded=body.include_superseded,
        )

    async def _event_stream() -> AsyncIterator[str]:
        async for event_payload in rag_service.stream_answer(
            tenant_id=target_tenant,
            session_id=body.session_id,
            query=body.query,
            request_id=ctx.request_id,
            top_k=body.top_k,
            search_mode=body.search_mode,
            include_superseded=body.include_superseded,
        ):
            yield format_sse_event(str(event_payload["event"]), event_payload["data"])

    return StreamingResponse(
        _event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
