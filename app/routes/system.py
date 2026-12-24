"""UI, liveness, and readiness routes (`GET /`, `/ui`, `/healthz`, `/readyz`)."""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import FileResponse, JSONResponse

from core.config import get_settings

from ..dependencies import (
    default_db_health_check,
    default_mcp_health_check,
    ensure_initialized,
)
from ..schemas import HealthResponse, ReadyResponse

router = APIRouter()
_STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


@router.get("/", include_in_schema=False)
@router.get("/ui", include_in_schema=False)
async def serve_ui() -> FileResponse:
    """Serve the Small Web UI shell."""
    return FileResponse(_STATIC_DIR / "index.html")


@router.get("/healthz", response_model=HealthResponse)
async def healthz() -> HealthResponse:
    """Lightweight process liveness probe."""
    return HealthResponse(status="ok")


@router.get("/readyz", response_model=ReadyResponse)
async def readyz(
    request: Request,
    _: Annotated[None, Depends(ensure_initialized)],
) -> JSONResponse:
    """Readiness probe verifying configuration, PostgreSQL + pgvector, and MCP reachability."""
    settings = get_settings()
    checks: dict[str, str] = {}

    config_ok = bool(settings.chat_model and settings.embedding_model and settings.database_url)
    checks["config"] = "ok" if config_ok else "missing_settings"

    db_check = getattr(request.app.state, "db_health_check", default_db_health_check)
    db_ok = False
    try:
        res = db_check()
        db_ok = bool(await res if inspect.isawaitable(res) else res)
        checks["postgres"] = "ok" if db_ok else "unhealthy"
        checks["pgvector"] = "ok" if db_ok else "unhealthy"
    except Exception as err:
        checks["postgres"] = f"error: {err}"
        checks["pgvector"] = "unhealthy"

    mcp_ok = True
    if (settings.mock_api_url or "").strip():
        mcp_check = getattr(request.app.state, "mcp_health_check", default_mcp_health_check)
        mcp_ok = False
        try:
            mcp_res = mcp_check()
            mcp_ok = bool(await mcp_res if inspect.isawaitable(mcp_res) else mcp_res)
            checks["mcp"] = "ok" if mcp_ok else "unhealthy"
        except Exception as err:
            checks["mcp"] = f"error: {err}"
    else:
        checks["mcp"] = "skipped"

    all_ready = config_ok and db_ok and mcp_ok
    payload = ReadyResponse(
        status="ready" if all_ready else "not_ready",
        postgres=db_ok,
        config=config_ok,
        details=checks,
        checks=checks,
    )
    return JSONResponse(
        status_code=status.HTTP_200_OK if all_ready else status.HTTP_503_SERVICE_UNAVAILABLE,
        content=payload.model_dump(),
    )
