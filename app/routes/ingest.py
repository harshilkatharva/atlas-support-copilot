"""Knowledge base ingestion route (`POST /ingest`)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status

from core.config import get_settings
from ingest.pipeline import IngestionPipeline

from ..auth import resolve_tenant_context, verify_body_tenant
from ..dependencies import ensure_initialized
from ..rate_limit import TenantRateLimiter
from ..schemas import IngestRequest, IngestResponse

router = APIRouter()


def _resolve_ingest_tenant(body: IngestRequest, request: Request) -> str:
    settings = get_settings()
    header_tenant = request.headers.get("X-Tenant-ID")
    if header_tenant is not None:
        ctx = resolve_tenant_context(
            request,
            x_tenant_id=header_tenant,
            x_api_key=request.headers.get("X-API-Key"),
        )
        if "tenant_id" in body.model_fields_set:
            return verify_body_tenant(ctx, body.tenant_id)
        return ctx.tenant_id

    raw_body_tenant = body.tenant_id.strip().lower()
    if not raw_body_tenant:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="tenant_id or X-Tenant-ID header is required.",
        )
    registered = {t.strip().lower() for t in settings.registered_tenants}
    if raw_body_tenant != "all" and raw_body_tenant not in registered:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Unknown or unauthorized tenant '{raw_body_tenant}'.",
        )
    return raw_body_tenant


@router.post("/ingest", response_model=IngestResponse)
async def ingest_documents(
    body: IngestRequest,
    request: Request,
    _: Annotated[None, Depends(ensure_initialized)],
) -> IngestResponse:
    """Ingest tenant-scoped KB documents from disk into pgvector."""
    target_tenant = _resolve_ingest_tenant(body, request)
    limiter: TenantRateLimiter | None = getattr(request.app.state, "rate_limiter", None)
    if limiter is not None and target_tenant != "all":
        limiter.check(target_tenant)
    pipeline: IngestionPipeline | None = getattr(request.app.state, "ingestion_pipeline", None)
    if pipeline is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Ingestion pipeline is not initialized (check embedding/database config).",
        )

    ingest_result = await pipeline.ingest_directory(
        kb_dir=Path(body.path),
        tenant_id=target_tenant,
        force_reindex=body.force_reindex,
    )
    return IngestResponse(
        documents_processed=ingest_result.documents_processed,
        chunks_created=ingest_result.chunks_created,
        skipped=ingest_result.skipped,
        warnings=ingest_result.warnings,
        errors=ingest_result.errors,
    )
