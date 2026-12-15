"""Standalone FastAPI mock service for tickets, orders, refund drafts, and fault injection."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from mock_api.models import (
    FaultConfig,
    FaultStatusResponse,
    HealthResponse,
    OrderRecord,
    RefundDraftRequest,
    RefundDraftResponse,
    TicketRecord,
)
from mock_api.store import MockDataStore

_HEALTH_LOG_RE = re.compile(r'"(?:GET|HEAD)\s+/healthz(?:\?[^"]*)?\s+HTTP/[^"]+"\s+(\d{3})')


class _HealthCheckAccessFilter(logging.Filter):
    """Suppress 200 OK /healthz access logs while keeping failures/non-200 statuses."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 5:
            path = str(args[2]).split("?", 1)[0]
            if path == "/healthz":
                try:
                    return int(str(args[4])) != 200
                except (TypeError, ValueError):
                    return True
            return True

        match = _HEALTH_LOG_RE.search(record.getMessage())
        if match:
            return match.group(1) != "200"
        return True


def _install_health_log_filter() -> None:
    access_logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, _HealthCheckAccessFilter) for f in access_logger.filters):
        access_logger.addFilter(_HealthCheckAccessFilter())


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Initialize mock data store on application startup."""
    _install_health_log_filter()
    app.state.store = MockDataStore()
    yield


app = FastAPI(
    title="Atlas Mock Support API",
    version="0.1.0",
    description="Seeded ticket, order, and refund-draft backend with fault injection.",
    lifespan=lifespan,
)


def _get_store(request: Request) -> MockDataStore:
    """Return initialized MockDataStore, creating lazily if lifespan was skipped."""
    store = getattr(request.app.state, "store", None)
    if not isinstance(store, MockDataStore):
        store = MockDataStore()
        request.app.state.store = store
    return store


def _resolve_tenant(
    header_tenant: str | None,
    param_tenant: str | None,
) -> str:
    """Resolve and cross-check tenant identity from header and optional query/body field."""
    norm_header = header_tenant.strip() if header_tenant else None
    norm_param = param_tenant.strip() if param_tenant else None

    if not norm_header and not norm_param:
        raise HTTPException(
            status_code=400,
            detail="Missing tenant identity: provide X-Tenant-ID header or tenant_id.",
        )

    if norm_header and norm_param and norm_header != norm_param:
        raise HTTPException(
            status_code=403,
            detail="Tenant mismatch between X-Tenant-ID header and tenant_id parameter.",
        )

    return norm_header or norm_param or ""


async def _apply_faults(
    request: Request,
    store: MockDataStore,
    inject_delay_ms: str | None,
    inject_status: str | None,
) -> JSONResponse | None:
    """Apply header-driven or configured fault injection for API requests."""
    delay_ms = 0
    status_code: int | None = None

    active_fault = store.get_fault()
    path = request.url.path
    matches_target = active_fault.target_path is None or path.startswith(active_fault.target_path)
    if matches_target:
        delay_ms = active_fault.delay_ms
        status_code = active_fault.status_code

    if inject_delay_ms is not None:
        try:
            delay_ms = max(0, int(inject_delay_ms))
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail="Invalid X-Inject-Delay-Ms header; expected integer.",
            ) from exc

    if inject_status is not None:
        try:
            parsed_status = int(inject_status)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail="Invalid X-Inject-Status header; expected integer status code.",
            ) from exc
        if not 400 <= parsed_status <= 599:
            raise HTTPException(
                status_code=400,
                detail="X-Inject-Status must be between 400 and 599.",
            )
        status_code = parsed_status

    if delay_ms > 0:
        await asyncio.sleep(delay_ms / 1000.0)

    if status_code is not None:
        return JSONResponse(
            status_code=status_code,
            content={"detail": f"Injected fault HTTP {status_code} on {path}."},
        )

    return None


@app.get("/healthz", response_model=HealthResponse)
async def healthz() -> HealthResponse:
    """Liveness check endpoint."""
    return HealthResponse(status="ok")


@app.get("/tickets/{ticket_id}", response_model=TicketRecord)
async def get_ticket(
    ticket_id: str,
    request: Request,
    tenant_id: str | None = Query(default=None),
    x_tenant_id: str | None = Header(default=None, alias="X-Tenant-ID"),
    x_inject_delay_ms: str | None = Header(default=None, alias="X-Inject-Delay-Ms"),
    x_inject_status: str | None = Header(default=None, alias="X-Inject-Status"),
) -> TicketRecord | JSONResponse:
    """Fetch a tenant-owned support ticket by ID."""
    store = _get_store(request)
    fault_response = await _apply_faults(request, store, x_inject_delay_ms, x_inject_status)
    if fault_response is not None:
        return fault_response

    caller_tenant = _resolve_tenant(x_tenant_id, tenant_id)
    ticket = store.get_ticket(ticket_id)
    if ticket is None:
        raise HTTPException(status_code=404, detail=f"Ticket '{ticket_id}' not found.")

    if ticket.tenant_id != caller_tenant:
        raise HTTPException(
            status_code=403,
            detail="Forbidden: ticket belongs to another tenant.",
        )

    return ticket


@app.get("/orders/{order_id}", response_model=OrderRecord)
async def get_order(
    order_id: str,
    request: Request,
    tenant_id: str | None = Query(default=None),
    x_tenant_id: str | None = Header(default=None, alias="X-Tenant-ID"),
    x_inject_delay_ms: str | None = Header(default=None, alias="X-Inject-Delay-Ms"),
    x_inject_status: str | None = Header(default=None, alias="X-Inject-Status"),
) -> OrderRecord | JSONResponse:
    """Fetch a tenant-owned order by ID."""
    store = _get_store(request)
    fault_response = await _apply_faults(request, store, x_inject_delay_ms, x_inject_status)
    if fault_response is not None:
        return fault_response

    caller_tenant = _resolve_tenant(x_tenant_id, tenant_id)
    order = store.get_order(order_id)
    if order is None:
        raise HTTPException(status_code=404, detail=f"Order '{order_id}' not found.")

    if order.tenant_id != caller_tenant:
        raise HTTPException(
            status_code=403,
            detail="Forbidden: order belongs to another tenant.",
        )

    return order


@app.post("/refunds/draft", response_model=RefundDraftResponse, status_code=201)
async def create_refund_draft(
    payload: RefundDraftRequest,
    request: Request,
    x_tenant_id: str | None = Header(default=None, alias="X-Tenant-ID"),
    x_inject_delay_ms: str | None = Header(default=None, alias="X-Inject-Delay-Ms"),
    x_inject_status: str | None = Header(default=None, alias="X-Inject-Status"),
) -> RefundDraftResponse | JSONResponse:
    """Idempotently create a refund draft for a tenant-owned order."""
    store = _get_store(request)
    fault_response = await _apply_faults(request, store, x_inject_delay_ms, x_inject_status)
    if fault_response is not None:
        return fault_response

    caller_tenant = _resolve_tenant(x_tenant_id, payload.tenant_id)
    draft, error_detail, status_code = await store.get_or_create_refund_draft(
        caller_tenant,
        payload,
    )
    if draft is None:
        raise HTTPException(status_code=status_code, detail=error_detail)

    return draft


@app.post("/_faults", response_model=FaultStatusResponse)
async def configure_faults(payload: FaultConfig, request: Request) -> FaultStatusResponse:
    """Configure persistent fault injection for testing resilience."""
    store = _get_store(request)
    fault = store.set_fault(payload)
    return FaultStatusResponse(status="configured", fault=fault)


@app.delete("/_faults", response_model=FaultStatusResponse)
async def clear_faults(request: Request) -> FaultStatusResponse:
    """Clear any configured fault injection."""
    store = _get_store(request)
    fault = store.clear_fault()
    return FaultStatusResponse(status="cleared", fault=fault)


@app.post("/_reset", response_model=HealthResponse)
async def reset_store(request: Request) -> HealthResponse:
    """Reload seed JSON files and reset in-memory drafts and faults."""
    store = _get_store(request)
    store.reload()
    return HealthResponse(status="ok")
