"""Knowledge base ingestion route (`POST /ingest`)."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status

from core.config import get_settings
from gateway.budgets import BudgetTracker
from gateway.exceptions import BudgetExceededError
from gateway.traces import RequestTraceRecord, TraceStoreProtocol
from ingest.pipeline import IngestionPipeline

from ..auth import TenantContext, resolve_ingest_context, verify_body_tenant
from ..dependencies import ensure_initialized
from ..rate_limit import TenantRateLimiter
from ..schemas import IngestRequest, IngestResponse

router = APIRouter()


def _resolve_safe_ingest_dir(raw_path: str, target_tenant: str) -> Path:
    """Canonicalize `raw_path` and ensure it stays within `INGEST_KB_ROOT` (and tenant scope)."""
    settings = get_settings()
    allowed_root = Path(settings.ingest_kb_root).resolve()
    candidate = Path(raw_path).resolve()

    if not candidate.is_relative_to(allowed_root):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Ingestion path must stay within the configured KB root.",
        )

    if target_tenant != "all" and candidate != allowed_root:
        tenant_root = (allowed_root / target_tenant).resolve()
        if not candidate.is_relative_to(tenant_root):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"Ingestion path for tenant '{target_tenant}' must stay within "
                    f"'{settings.ingest_kb_root}' or its '{target_tenant}' subdirectory."
                ),
            )

    return candidate


@router.post("/ingest", response_model=IngestResponse)
async def ingest_documents(
    body: IngestRequest,
    request: Request,
    ctx: Annotated[TenantContext, Depends(resolve_ingest_context)],
    _: Annotated[None, Depends(ensure_initialized)],
) -> IngestResponse:
    """Ingest tenant-scoped KB documents from the allowed KB root into pgvector."""
    start = time.perf_counter()
    body_tenant = body.tenant_id if "tenant_id" in body.model_fields_set else None
    target_tenant = verify_body_tenant(ctx, body_tenant)
    safe_kb_dir = _resolve_safe_ingest_dir(body.path, target_tenant)

    limiter: TenantRateLimiter | None = getattr(request.app.state, "rate_limiter", None)
    if limiter is not None:
        limiter.check(target_tenant)

    budget_tracker: BudgetTracker | None = getattr(request.app.state, "budget_tracker", None)
    if budget_tracker is not None:
        budget_tracker.check_request_budget(target_tenant)

    pipeline: IngestionPipeline | None = getattr(request.app.state, "ingestion_pipeline", None)
    if pipeline is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Ingestion pipeline is not initialized (check embedding/database config).",
        )

    ingest_result = await pipeline.ingest_directory(
        kb_dir=safe_kb_dir,
        tenant_id=target_tenant,
        force_reindex=body.force_reindex,
    )
    ingest_cost = float(getattr(ingest_result, "cost_usd", 0.0) or 0.0)
    ingest_tokens = int(getattr(ingest_result, "tokens_used", 0) or 0)

    budget_error: BudgetExceededError | None = None
    if budget_tracker is not None and ingest_cost > 0.0:
        try:
            await budget_tracker.check_and_record_async(
                target_tenant,
                ingest_cost,
                request_cost_usd=ingest_cost,
                record_on_exceed=True,
            )
        except BudgetExceededError as err:
            budget_error = err

    trace_store: TraceStoreProtocol | None = getattr(request.app.state, "trace_store", None)
    if trace_store is not None:
        settings = get_settings()
        trace_status = (
            "budget_exceeded"
            if budget_error is not None
            else ("completed" if not ingest_result.errors else "completed_with_errors")
        )
        await trace_store.record(
            RequestTraceRecord(
                request_id=ctx.request_id,
                tenant_id=target_tenant,
                session_id="ingest",
                mode="ingest",
                model=settings.embedding_model,
                provider="google",
                prompt_tokens=ingest_tokens,
                completion_tokens=0,
                total_tokens=ingest_tokens,
                latency_ms=round((time.perf_counter() - start) * 1000, 2),
                cost_usd=ingest_cost,
                status=trace_status,
            )
        )

    if budget_error is not None:
        raise budget_error

    return IngestResponse(
        documents_processed=ingest_result.documents_processed,
        chunks_created=ingest_result.chunks_created,
        skipped=ingest_result.skipped,
        tokens_used=ingest_tokens,
        cost_usd=ingest_cost,
        warnings=ingest_result.warnings,
        errors=ingest_result.errors,
    )
