"""Tenant context extraction and authentication boundary for FastAPI."""

from __future__ import annotations

from uuid import uuid4

from fastapi import Header, HTTPException, Request, status
from pydantic import BaseModel

from core.config import get_settings


class TenantContext(BaseModel):
    """Validated per-request tenant identity and correlation ID."""

    tenant_id: str
    request_id: str


def resolve_tenant_context(
    request: Request,
    x_tenant_id: str | None = Header(default=None, alias="X-Tenant-ID"),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> TenantContext:
    """Resolve and validate TenantContext from request headers."""
    request_id = getattr(request.state, "request_id", None) or uuid4().hex

    if x_tenant_id is None or not x_tenant_id.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or empty X-Tenant-ID header.",
        )

    tenant = x_tenant_id.strip().lower()
    settings = get_settings()
    registered = {t.strip().lower() for t in settings.registered_tenants}
    if tenant not in registered:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Unknown or unauthorized tenant '{tenant}'.",
        )

    if settings.tenant_api_keys:
        expected_key = settings.tenant_api_keys.get(tenant)
        if not x_api_key:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing X-API-Key header.",
            )
        if expected_key is None or x_api_key != expected_key:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Invalid API key for tenant.",
            )

    return TenantContext(tenant_id=tenant, request_id=request_id)


def verify_body_tenant(ctx: TenantContext, body_tenant_id: str | None) -> str:
    """Ensure any body-level tenant_id matches the authenticated TenantContext."""
    if body_tenant_id is not None and body_tenant_id.strip():
        normalized = body_tenant_id.strip().lower()
        if normalized != ctx.tenant_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"Body tenant_id '{normalized}' does not match "
                    f"authenticated X-Tenant-ID '{ctx.tenant_id}'."
                ),
            )
    return ctx.tenant_id


__all__ = [
    "TenantContext",
    "resolve_tenant_context",
    "verify_body_tenant",
]
