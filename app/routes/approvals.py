"""Human-in-the-loop approval listing and decision routes (`GET /approvals`, `POST /approvals/{id}/decision`)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from agent.approvals import ApprovalDecisionRequest, ApprovalDecisionResponse, ApprovalService

from ..auth import TenantContext, resolve_tenant_context, verify_body_tenant
from ..dependencies import ensure_initialized
from ..rate_limit import enforce_tenant_rate_limit

router = APIRouter()


def _get_approval_service(request: Request) -> ApprovalService:
    service: ApprovalService | None = getattr(request.app.state, "approval_service", None)
    if service is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Approval service is not initialized.",
        )
    return service


@router.get("/approvals")
async def list_pending_approvals(
    request: Request,
    ctx: Annotated[TenantContext, Depends(resolve_tenant_context)],
    _: Annotated[None, Depends(ensure_initialized)],
    session_id: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    """List pending human approval checkpoints for the authenticated tenant."""
    approval_service = _get_approval_service(request)
    pending = await approval_service.list_pending(ctx.tenant_id, session_id=session_id)
    return {
        "tenant_id": ctx.tenant_id,
        "approvals": [item.model_dump(mode="json") for item in pending],
    }


@router.post("/approvals/{approval_id}/decision", response_model=ApprovalDecisionResponse)
async def decide_approval(
    approval_id: str,
    body: ApprovalDecisionRequest,
    request: Request,
    ctx: Annotated[TenantContext, Depends(resolve_tenant_context)],
    _: Annotated[None, Depends(ensure_initialized)],
    __: Annotated[None, Depends(enforce_tenant_rate_limit)],
) -> ApprovalDecisionResponse:
    """Atomically approve or reject a pending refund-draft checkpoint."""
    target_tenant = verify_body_tenant(ctx, body.tenant_id)
    approval_service = _get_approval_service(request)
    return await approval_service.decide(
        tenant_id=target_tenant,
        approval_id=approval_id,
        decision=body.decision,
        reviewer_id=body.reviewer_id,
        description=body.description,
    )
