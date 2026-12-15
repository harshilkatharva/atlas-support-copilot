"""Tenant-scoped session memory history route (`GET /sessions/{session_id}`)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status

from memory.manager import SessionMemoryManager

from ..auth import TenantContext, resolve_tenant_context
from ..dependencies import ensure_initialized
from ..schemas import SessionHistoryResponse

router = APIRouter()


@router.get("/sessions/{session_id}", response_model=SessionHistoryResponse)
async def get_session_history(
    session_id: str,
    request: Request,
    ctx: Annotated[TenantContext, Depends(resolve_tenant_context)],
    _: Annotated[None, Depends(ensure_initialized)],
) -> SessionHistoryResponse:
    """Fetch persisted summary and active messages for a tenant session."""
    memory_mgr: SessionMemoryManager | None = getattr(request.app.state, "memory_manager", None)
    if memory_mgr is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Session memory manager is not initialized.",
        )

    state = await memory_mgr.get_context(ctx.tenant_id, session_id)
    return SessionHistoryResponse(
        tenant_id=state.tenant_id,
        session_id=state.session_id,
        summary=state.summary,
        messages=state.messages,
        total_tokens=state.total_tokens,
        compacted_count=state.compacted_count,
    )
