"""Tenant-scoped observability trace and spend budget routes (`GET /traces`, `GET /budgets`)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from gateway.budgets import BudgetTracker
from gateway.traces import TraceStoreProtocol

from ..auth import TenantContext, resolve_tenant_context
from ..dependencies import ensure_initialized
from ..schemas import TenantBudgetResponse

router = APIRouter()


@router.get("/traces")
async def list_tenant_traces(
    request: Request,
    ctx: Annotated[TenantContext, Depends(resolve_tenant_context)],
    _: Annotated[None, Depends(ensure_initialized)],
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
) -> dict[str, Any]:
    """Return recent request execution traces strictly scoped to the authenticated tenant."""
    trace_store: TraceStoreProtocol | None = getattr(request.app.state, "trace_store", None)
    if trace_store is None:
        return {"tenant_id": ctx.tenant_id, "traces": []}
    records = await trace_store.list_traces(ctx.tenant_id, limit=limit)
    return {
        "tenant_id": ctx.tenant_id,
        "traces": [rec.model_dump(mode="json") for rec in records],
    }


@router.get("/budgets", response_model=TenantBudgetResponse)
async def get_tenant_budget_status(
    request: Request,
    ctx: Annotated[TenantContext, Depends(resolve_tenant_context)],
    _: Annotated[None, Depends(ensure_initialized)],
) -> TenantBudgetResponse:
    """Return strictly tenant-scoped daily USD budget consumption and limit."""
    budget_tracker: BudgetTracker | None = getattr(request.app.state, "budget_tracker", None)
    if budget_tracker is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Budget tracker is not initialized.",
        )
    if getattr(budget_tracker, "store", None) is not None:
        await budget_tracker.sync_from_store()
    snapshot = budget_tracker.get_status(ctx.tenant_id)
    return TenantBudgetResponse(
        tenant_id=snapshot.tenant_id,
        tenant_daily_usd=snapshot.tenant_daily_usd,
        tenant_daily_limit_usd=snapshot.tenant_daily_limit_usd,
    )
