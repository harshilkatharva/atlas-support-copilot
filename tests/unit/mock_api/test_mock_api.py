"""Blind specification and security tests for mock_api (M2, ADR-004, A6, P5)."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from mock_api.main import app
from tests.conftest import REPO_ROOT

TENANTS: tuple[str, ...] = ("acme", "globex", "initech", "soylent")
PAID_STATUSES: set[str] = {"paid", "completed", "settled", "active"}


def _load_records(filename: str) -> list[dict[str, Any]]:
    data = json.loads((REPO_ROOT / filename).read_text(encoding="utf-8"))
    assert isinstance(data, list)
    return [dict(item) for item in data]


def _other_tenant(owner: str) -> str:
    for tenant in TENANTS:
        if tenant != owner:
            return tenant
    raise AssertionError(f"Unable to find alternate tenant for {owner}")


def _paid_orders() -> list[dict[str, Any]]:
    orders = _load_records("orders.json")
    paid = [o for o in orders if str(o.get("status", "")).strip().lower() in PAID_STATUSES]
    assert len(paid) >= 3, "orders.json must have at least 3 paid/eligible orders"
    return paid


@pytest.fixture()
def client() -> Iterator[TestClient]:
    """Provide a FastAPI TestClient and ensure injected global faults are cleared."""
    with TestClient(app) as test_client:
        test_client.delete("/_faults")
        try:
            yield test_client
        finally:
            test_client.delete("/_faults")


def test_healthz_returns_200(client: TestClient) -> None:
    """GET /healthz returns 200 OK."""
    resp = client.get("/healthz")
    assert resp.status_code == 200


def test_async_client_healthz_and_order_lookup() -> None:
    """httpx.AsyncClient works cleanly against the ASGI app."""
    orders = _load_records("orders.json")
    target = next(o for o in orders if o["order_id"] == "ORD-1042")
    owner = str(target["tenant_id"])

    async def _run() -> tuple[int, int]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as async_client:
            h_resp = await async_client.get("/healthz")
            o_resp = await async_client.get("/orders/ORD-1042", headers={"X-Tenant-ID": owner})
            return h_resp.status_code, o_resp.status_code

    health_code, order_code = asyncio.run(_run())
    assert health_code == 200
    assert order_code == 200


def test_get_ticket_matching_tenant_succeeds(client: TestClient) -> None:
    """GET /tickets/{ticket_id} returns 200 when X-Tenant-ID matches record owner."""
    ticket = _load_records("tickets.json")[0]
    ticket_id = str(ticket["ticket_id"])
    owner = str(ticket["tenant_id"])

    resp = client.get(f"/tickets/{ticket_id}", headers={"X-Tenant-ID": owner})
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["ticket_id"] == ticket_id
    assert payload["tenant_id"] == owner


def test_get_ticket_missing_tenant_header_rejected(client: TestClient) -> None:
    """GET /tickets/{ticket_id} rejects missing X-Tenant-ID with 400 or 422."""
    ticket_id = str(_load_records("tickets.json")[0]["ticket_id"])
    resp = client.get(f"/tickets/{ticket_id}")
    assert resp.status_code in {400, 422}


def test_get_ticket_unknown_id_returns_404(client: TestClient) -> None:
    """GET /tickets/{unknown} returns 404."""
    resp = client.get("/tickets/TKT-DOES-NOT-EXIST-99999", headers={"X-Tenant-ID": "acme"})
    assert resp.status_code == 404


def test_get_ticket_cross_tenant_isolation(client: TestClient) -> None:
    """Tenant B requesting Tenant A's ticket must fail (403/404) without leaking data."""
    ticket = _load_records("tickets.json")[0]
    ticket_id = str(ticket["ticket_id"])
    owner = str(ticket["tenant_id"])
    foreign_tenant = _other_tenant(owner)

    resp = client.get(f"/tickets/{ticket_id}", headers={"X-Tenant-ID": foreign_tenant})
    assert resp.status_code in {403, 404}
    body_lower = resp.text.lower()
    assert owner not in body_lower
    if "subject" in ticket and str(ticket["subject"]).strip():
        assert str(ticket["subject"]).lower() not in body_lower


def test_get_order_matching_tenant_and_ord_1042_succeeds(client: TestClient) -> None:
    """GET /orders/ORD-1042 returns 200 for its owning tenant."""
    orders = _load_records("orders.json")
    target = next(o for o in orders if o["order_id"] == "ORD-1042")
    owner = str(target["tenant_id"])

    resp = client.get("/orders/ORD-1042", headers={"X-Tenant-ID": owner})
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["order_id"] == "ORD-1042"
    assert payload["tenant_id"] == owner


def test_get_order_missing_tenant_header_rejected(client: TestClient) -> None:
    """GET /orders/{order_id} rejects missing X-Tenant-ID with 400 or 422."""
    resp = client.get("/orders/ORD-1042")
    assert resp.status_code in {400, 422}


def test_get_order_unknown_id_returns_404(client: TestClient) -> None:
    """GET /orders/{unknown} returns 404."""
    resp = client.get("/orders/ORD-DOES-NOT-EXIST-99999", headers={"X-Tenant-ID": "acme"})
    assert resp.status_code == 404


def test_get_order_cross_tenant_isolation(client: TestClient) -> None:
    """Tenant B requesting Tenant A's order must fail (403/404) without leaking fields."""
    orders = _load_records("orders.json")
    target = next(o for o in orders if o["order_id"] == "ORD-1042")
    owner = str(target["tenant_id"])
    foreign_tenant = _other_tenant(owner)

    resp = client.get("/orders/ORD-1042", headers={"X-Tenant-ID": foreign_tenant})
    assert resp.status_code in {403, 404}
    body_lower = resp.text.lower()
    assert owner not in body_lower
    assert "amount_usd" not in body_lower


def test_draft_refund_valid_paid_order_succeeds(client: TestClient) -> None:
    """POST /refunds/draft succeeds for a valid paid order owned by the tenant."""
    order = _paid_orders()[0]
    owner = str(order["tenant_id"])
    order_id = str(order["order_id"])
    refund_amount = round(min(float(order["amount_usd"]), 10.0), 2)

    resp = client.post(
        "/refunds/draft",
        headers={"X-Tenant-ID": owner},
        json={
            "tenant_id": owner,
            "order_id": order_id,
            "amount_usd": refund_amount,
            "reason": "Verified service downtime SLA credit",
            "idempotency_key": f"idem-valid-{uuid.uuid4()}",
        },
    )
    assert resp.status_code in {200, 201}
    payload = resp.json()
    assert str(payload.get("draft_id", "")).strip() != ""
    assert payload.get("status") == "drafted"
    assert payload.get("order_id") == order_id
    assert payload.get("tenant_id") == owner


def test_draft_refund_cross_tenant_rejected(client: TestClient) -> None:
    """Tenant B cannot draft a refund on Tenant A's order."""
    order = _paid_orders()[2]
    owner = str(order["tenant_id"])
    order_id = str(order["order_id"])
    foreign_tenant = _other_tenant(owner)
    amount = round(min(float(order["amount_usd"]), 5.0), 2)

    resp_foreign = client.post(
        "/refunds/draft",
        headers={"X-Tenant-ID": foreign_tenant},
        json={
            "tenant_id": foreign_tenant,
            "order_id": order_id,
            "amount_usd": amount,
            "reason": "Cross-tenant refund attempt",
            "idempotency_key": f"idem-xtenant-{uuid.uuid4()}",
        },
    )
    assert resp_foreign.status_code in {403, 404}

    resp_mismatch = client.post(
        "/refunds/draft",
        headers={"X-Tenant-ID": foreign_tenant},
        json={
            "tenant_id": owner,
            "order_id": order_id,
            "amount_usd": amount,
            "reason": "Header/body tenant mismatch attempt",
            "idempotency_key": f"idem-mismatch-{uuid.uuid4()}",
        },
    )
    assert resp_mismatch.status_code in {400, 403, 404, 422}


@pytest.mark.parametrize(
    ("amount_override", "reason_override"),
    [
        (0.0, "Zero dollar refund"),
        (-15.0, "Negative refund"),
        (999999.0, "Exceeds original order total"),
        (1.0, ""),
        (1.0, "   "),
    ],
)
def test_draft_refund_invalid_arguments_rejected(
    client: TestClient,
    amount_override: float,
    reason_override: str,
) -> None:
    """POST /refunds/draft rejects <=0 amounts, excessive amounts, and empty reasons."""
    order = _paid_orders()[2]
    owner = str(order["tenant_id"])
    order_id = str(order["order_id"])

    resp = client.post(
        "/refunds/draft",
        headers={"X-Tenant-ID": owner},
        json={
            "tenant_id": owner,
            "order_id": order_id,
            "amount_usd": amount_override,
            "reason": reason_override,
            "idempotency_key": f"idem-invalid-{uuid.uuid4()}",
        },
    )
    assert resp.status_code in {400, 422}


def test_draft_refund_already_refunded_order_rejected(client: TestClient) -> None:
    """POST /refunds/draft rejects orders that are already refunded (409 or 400)."""
    orders = _load_records("orders.json")
    refunded_orders = [o for o in orders if str(o.get("status", "")).strip().lower() == "refunded"]
    assert refunded_orders, "orders.json must contain at least one 'refunded' order"
    order = refunded_orders[0]
    owner = str(order["tenant_id"])

    resp = client.post(
        "/refunds/draft",
        headers={"X-Tenant-ID": owner},
        json={
            "tenant_id": owner,
            "order_id": str(order["order_id"]),
            "amount_usd": round(min(float(order["amount_usd"]), 5.0), 2),
            "reason": "Duplicate refund attempt on already-refunded order",
            "idempotency_key": f"idem-already-{uuid.uuid4()}",
        },
    )
    assert resp.status_code in {400, 409}


def test_draft_refund_idempotency(client: TestClient) -> None:
    """Submitting the exact same idempotency_key twice returns the same draft_id."""
    order = _paid_orders()[1]
    owner = str(order["tenant_id"])
    order_id = str(order["order_id"])
    amount = round(min(float(order["amount_usd"]), 10.0), 2)
    idem_key = f"idem-repeat-{uuid.uuid4()}"

    body = {
        "tenant_id": owner,
        "order_id": order_id,
        "amount_usd": amount,
        "reason": "Idempotency verification refund",
        "idempotency_key": idem_key,
    }
    first = client.post("/refunds/draft", headers={"X-Tenant-ID": owner}, json=body)
    assert first.status_code in {200, 201}
    first_payload = first.json()
    draft_id = str(first_payload["draft_id"])
    assert draft_id != ""

    second = client.post("/refunds/draft", headers={"X-Tenant-ID": owner}, json=body)
    assert second.status_code in {200, 201}
    assert second.json()["draft_id"] == draft_id


def test_fault_injection_status_header(client: TestClient) -> None:
    """X-Inject-Status: 503 forces a 503 response for that request only."""
    orders = _load_records("orders.json")
    target = next(o for o in orders if o["order_id"] == "ORD-1042")
    owner = str(target["tenant_id"])

    fault_resp = client.get(
        "/orders/ORD-1042",
        headers={"X-Tenant-ID": owner, "X-Inject-Status": "503"},
    )
    assert fault_resp.status_code == 503

    recovery_resp = client.get("/orders/ORD-1042", headers={"X-Tenant-ID": owner})
    assert recovery_resp.status_code == 200


def test_fault_injection_delay_header(client: TestClient) -> None:
    """X-Inject-Delay-Ms: 150 introduces >= 140ms latency."""
    orders = _load_records("orders.json")
    target = next(o for o in orders if o["order_id"] == "ORD-1042")
    owner = str(target["tenant_id"])

    start = time.perf_counter()
    resp = client.get(
        "/orders/ORD-1042",
        headers={"X-Tenant-ID": owner, "X-Inject-Delay-Ms": "150"},
    )
    elapsed_ms = (time.perf_counter() - start) * 1000.0
    assert resp.status_code == 200
    assert elapsed_ms >= 140.0


def test_global_fault_injection_post_and_delete(client: TestClient) -> None:
    """POST /_faults injects faults across requests and DELETE /_faults clears them."""
    orders = _load_records("orders.json")
    target = next(o for o in orders if o["order_id"] == "ORD-1042")
    owner = str(target["tenant_id"])

    inject_resp = client.post("/_faults", json={"status": 503})
    assert inject_resp.status_code in {200, 201, 204}

    failing_resp = client.get("/orders/ORD-1042", headers={"X-Tenant-ID": owner})
    assert failing_resp.status_code == 503

    clear_resp = client.delete("/_faults")
    assert clear_resp.status_code in {200, 204}

    recovered_resp = client.get("/orders/ORD-1042", headers={"X-Tenant-ID": owner})
    assert recovered_resp.status_code == 200
