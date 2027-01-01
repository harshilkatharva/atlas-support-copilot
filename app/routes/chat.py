"""Grounded RAG and agentic chat route with guardrails, budgets, rate limiting, and tracing."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse

from agent import AgentRunResult, AgentRuntime
from agent.approvals import ApprovalService
from gateway.budgets import BudgetTracker
from gateway.exceptions import BudgetExceededError, sanitize_public_error_message
from gateway.observability import ObservabilityEvent, get_logger, safe_log
from gateway.traces import RequestTraceRecord, TraceStoreProtocol
from guardrails import GuardrailService
from rag.service import RAGChatService

from ..auth import TenantContext, resolve_tenant_context, verify_body_tenant
from ..dependencies import ensure_initialized
from ..rate_limit import enforce_tenant_rate_limit
from ..schemas import ChatRequest, ChatResponse

router = APIRouter()
_logger = get_logger("atlas.app.routes.chat")
_TOOL_TRACE_ACTIONS = frozenset({"retrieve_kb", "call_mcp_tool", "request_approval"})
_STREAM_REDACTION_HOLDBACK = 160


def format_sse_event(event: str, data: Any) -> str:
    """Serialize an event name and JSON/text payload into Server-Sent Events wire format."""
    payload = data if isinstance(data, str) else json.dumps(data)
    return f"event: {event}\ndata: {payload}\n\n"


def _dump_if_model(value: Any) -> Any:
    return value.model_dump(mode="json") if hasattr(value, "model_dump") else value


def _apply_output_guardrail(request: Request, response: ChatResponse) -> ChatResponse:
    guardrails: GuardrailService | None = getattr(request.app.state, "guardrail_service", None)
    if guardrails is None or not response.answer:
        return response
    checked = guardrails.inspect_output(response.answer)
    if not checked.redacted:
        return response
    return response.model_copy(
        update={
            "answer": checked.redacted_text,
            "guardrail_triggered": True,
        }
    )


async def _record_budget_and_trace(
    request: Request,
    response: ChatResponse,
    *,
    mode: str,
    check_budget: bool = True,
) -> None:
    budget_error: BudgetExceededError | None = None
    budget_tracker: BudgetTracker | None = getattr(request.app.state, "budget_tracker", None)
    if check_budget and budget_tracker is not None and response.cost_usd > 0.0:
        try:
            await budget_tracker.check_and_record_async(
                response.tenant_id,
                response.cost_usd,
                request_cost_usd=response.cost_usd,
                record_on_exceed=True,
            )
        except BudgetExceededError as err:
            budget_error = err

    trace_store: TraceStoreProtocol | None = getattr(request.app.state, "trace_store", None)
    if trace_store is not None:
        resolved_mode: Literal["rag", "agent"] = "agent" if mode == "agent" else "rag"
        await trace_store.record(
            RequestTraceRecord(
                request_id=response.request_id,
                tenant_id=response.tenant_id,
                session_id=response.session_id,
                mode=resolved_mode,
                model=response.model,
                provider=response.provider,
                prompt_tokens=response.prompt_tokens,
                completion_tokens=response.completion_tokens,
                total_tokens=response.tokens_used,
                latency_ms=response.latency_ms,
                cost_usd=response.cost_usd,
                fallback_used=response.fallback_used,
                guardrail_triggered=response.guardrail_triggered,
                status="budget_exceeded" if budget_error is not None else response.status,
            )
        )

    if budget_error is not None:
        raise budget_error


async def _run_agent_turn(
    request: Request,
    *,
    target_tenant: str,
    body: ChatRequest,
    query: str,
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
        query=query,
        top_k=body.top_k,
        search_mode=body.search_mode,
        include_superseded=body.include_superseded,
    )

    llm_service = getattr(request.app.state, "llm_service", None)
    resolved_model = result.model or str(getattr(llm_service, "model", "") or "")
    resolved_provider = result.provider or str(getattr(llm_service, "default_provider", "") or "")

    budget_tracker: BudgetTracker | None = getattr(request.app.state, "budget_tracker", None)
    if budget_tracker is not None and result.cost_usd > 0.0:
        try:
            await budget_tracker.check_and_record_async(
                result.tenant_id,
                result.cost_usd,
                request_cost_usd=result.cost_usd,
                record_on_exceed=True,
            )
        except BudgetExceededError as err:
            trace_store: TraceStoreProtocol | None = getattr(request.app.state, "trace_store", None)
            if trace_store is not None:
                await trace_store.record(
                    RequestTraceRecord(
                        request_id=result.request_id,
                        tenant_id=result.tenant_id,
                        session_id=result.session_id,
                        mode="agent",
                        model=resolved_model,
                        provider=resolved_provider,
                        prompt_tokens=result.prompt_tokens,
                        completion_tokens=result.completion_tokens,
                        total_tokens=result.tokens_used,
                        latency_ms=result.latency_ms,
                        cost_usd=result.cost_usd,
                        fallback_used=result.fallback_used,
                        guardrail_triggered=result.guardrail_triggered,
                        status="budget_exceeded",
                    )
                )
            raise err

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
        prompt_tokens=result.prompt_tokens,
        completion_tokens=result.completion_tokens,
        cost_usd=result.cost_usd,
        model=resolved_model,
        provider=resolved_provider,
        fallback_used=result.fallback_used,
        session_summary=result.session_summary,
        compacted=result.compacted,
        session_compacted=result.compacted,
        degraded_to_sparse=result.degraded_to_sparse,
        guardrail_triggered=result.guardrail_triggered,
        user_pinned=result.user_pinned,
        pin_reason=result.pin_reason,
        latency_ms=result.latency_ms,
    )


async def _stream_agent_events(
    request: Request,
    *,
    target_tenant: str,
    body: ChatRequest,
    query: str,
    request_id: str,
) -> AsyncIterator[str]:
    try:
        raw_response = await _run_agent_turn(
            request,
            target_tenant=target_tenant,
            body=body,
            query=query,
            request_id=request_id,
        )
        response = _apply_output_guardrail(request, raw_response)
        await _record_budget_and_trace(request, response, mode="agent", check_budget=False)
    except Exception as exc:
        safe_log(
            _logger,
            logging.ERROR,
            f"Streaming agent chat failed: {exc}",
            event=ObservabilityEvent.CHAT_REQUEST_FAILED,
            request_id=request_id,
            tenant_id=target_tenant,
            session_id=body.session_id,
        )
        yield format_sse_event(
            "error",
            {
                "detail": sanitize_public_error_message(exc),
                "request_id": request_id,
            },
        )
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


async def _stream_rag_events(
    request: Request,
    *,
    rag_service: RAGChatService,
    target_tenant: str,
    body: ChatRequest,
    query: str,
    request_id: str,
) -> AsyncIterator[str]:
    guardrails: GuardrailService | None = getattr(request.app.state, "guardrail_service", None)
    pending_text = ""
    stream_redacted = False

    def _safe_cut_index(buf: str, holdback: int) -> int:
        cut = len(buf) - holdback
        if cut <= 0:
            return 0
        # Avoid splitting an inserted redaction placeholder across SSE token chunks.
        for marker in ("[REDACTED_SECRET]", "[REDACTED_PII]"):
            start = max(0, cut - len(marker))
            idx = buf.find(marker, start)
            if 0 <= idx < cut < idx + len(marker):
                cut = idx
        return cut

    async for event_payload in rag_service.stream_answer(
        tenant_id=target_tenant,
        session_id=body.session_id,
        query=query,
        request_id=request_id,
        top_k=body.top_k,
        search_mode=body.search_mode,
        include_superseded=body.include_superseded,
    ):
        ev_name = str(event_payload["event"])
        ev_data = event_payload["data"]
        if ev_name == "token" and isinstance(ev_data, dict):
            delta_text = str(ev_data.get("delta") or "")
            if guardrails is not None:
                if delta_text:
                    pending_text += delta_text
                    checked = guardrails.inspect_output(pending_text)
                    if checked.redacted:
                        pending_text = checked.redacted_text
                        stream_redacted = True
                    cut = _safe_cut_index(pending_text, _STREAM_REDACTION_HOLDBACK)
                    if cut > 0:
                        emit_chunk, pending_text = pending_text[:cut], pending_text[cut:]
                        yield format_sse_event("token", {"delta": emit_chunk})
                continue
        elif ev_name == "done" and isinstance(ev_data, dict):
            if guardrails is not None and pending_text:
                checked_tail = guardrails.inspect_output(pending_text)
                if checked_tail.redacted:
                    pending_text = checked_tail.redacted_text
                    stream_redacted = True
                if pending_text:
                    yield format_sse_event("token", {"delta": pending_text})
                pending_text = ""

            done_resp = ChatResponse.model_validate(ev_data)
            done_resp = _apply_output_guardrail(request, done_resp)
            if stream_redacted and not done_resp.guardrail_triggered:
                done_resp = done_resp.model_copy(update={"guardrail_triggered": True})
            try:
                await _record_budget_and_trace(request, done_resp, mode="rag")
            except BudgetExceededError as err:
                yield format_sse_event(
                    "error",
                    {
                        "detail": sanitize_public_error_message(err),
                        "request_id": request_id,
                    },
                )
                return
            ev_data = done_resp.model_dump(mode="json")

        yield format_sse_event(ev_name, ev_data)


@router.post("/chat", response_model=ChatResponse)
async def chat(
    body: ChatRequest,
    request: Request,
    ctx: Annotated[TenantContext, Depends(resolve_tenant_context)],
    _: Annotated[None, Depends(ensure_initialized)],
    __: Annotated[None, Depends(enforce_tenant_rate_limit)],
) -> Any:
    """Execute tenant-scoped RAG (`mode='rag'`) or agent (`mode='agent'`) chat."""
    target_tenant = verify_body_tenant(ctx, body.tenant_id)

    budget_tracker: BudgetTracker | None = getattr(request.app.state, "budget_tracker", None)
    if budget_tracker is not None:
        budget_tracker.check_request_budget(target_tenant)

    guardrails: GuardrailService | None = getattr(request.app.state, "guardrail_service", None)
    effective_query = body.query
    if guardrails is not None:
        input_check = guardrails.inspect_input(body.query, tenant_id=target_tenant)
        if not input_check.allowed:
            blocked = ChatResponse(
                request_id=ctx.request_id,
                tenant_id=target_tenant,
                session_id=body.session_id,
                answer=input_check.reason or "Request blocked by safety guardrails.",
                citations=[],
                abstained=True,
                status="guardrail_blocked",
                guardrail_triggered=True,
            )
            await _record_budget_and_trace(
                request,
                blocked,
                mode=body.mode,
                check_budget=False,
            )
            if not body.stream:
                return blocked

            async def _blocked_stream() -> AsyncIterator[str]:
                yield format_sse_event("token", {"delta": blocked.answer})
                yield format_sse_event("done", blocked.model_dump(mode="json"))

            return StreamingResponse(
                _blocked_stream(),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )
        if input_check.sanitized_text:
            effective_query = input_check.sanitized_text

    if body.mode == "agent":
        if not body.stream:
            raw_agent = await _run_agent_turn(
                request,
                target_tenant=target_tenant,
                body=body,
                query=effective_query,
                request_id=ctx.request_id,
            )
            clean_agent = _apply_output_guardrail(request, raw_agent)
            await _record_budget_and_trace(
                request,
                clean_agent,
                mode="agent",
                check_budget=False,
            )
            return clean_agent

        return StreamingResponse(
            _stream_agent_events(
                request,
                target_tenant=target_tenant,
                body=body,
                query=effective_query,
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
        raw_rag = await rag_service.answer(
            tenant_id=target_tenant,
            session_id=body.session_id,
            query=effective_query,
            request_id=ctx.request_id,
            top_k=body.top_k,
            search_mode=body.search_mode,
            include_superseded=body.include_superseded,
        )
        clean_rag = _apply_output_guardrail(request, raw_rag)
        await _record_budget_and_trace(request, clean_rag, mode="rag")
        return clean_rag

    return StreamingResponse(
        _stream_rag_events(
            request,
            rag_service=rag_service,
            target_tenant=target_tenant,
            body=body,
            query=effective_query,
            request_id=ctx.request_id,
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
