"""Grounded RAG chat route supporting JSON and SSE (`POST /chat`)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse

from rag.service import RAGChatService

from ..auth import TenantContext, resolve_tenant_context, verify_body_tenant
from ..dependencies import ensure_initialized
from ..schemas import ChatRequest, ChatResponse

router = APIRouter()


def format_sse_event(event: str, data: Any) -> str:
    """Serialize an event name and JSON/text payload into Server-Sent Events wire format."""
    payload = data if isinstance(data, str) else json.dumps(data)
    return f"event: {event}\ndata: {payload}\n\n"


@router.post("/chat", response_model=ChatResponse)
async def chat(
    body: ChatRequest,
    request: Request,
    ctx: Annotated[TenantContext, Depends(resolve_tenant_context)],
    _: Annotated[None, Depends(ensure_initialized)],
) -> Any:
    """Execute tenant-scoped RAG chat (non-streaming JSON or SSE stream)."""
    target_tenant = verify_body_tenant(ctx, body.tenant_id)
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
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
