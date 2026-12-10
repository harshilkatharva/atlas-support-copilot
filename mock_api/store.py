"""In-memory data store and fault state for the standalone mock API."""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from pathlib import Path

from mock_api.models import (
    FaultConfig,
    OrderRecord,
    RefundDraftRequest,
    RefundDraftResponse,
    TicketRecord,
)


def resolve_data_dir() -> Path:
    """Resolve directory containing tickets.json and orders.json."""
    env_dir = os.getenv("MOCK_DATA_DIR")
    if env_dir:
        return Path(env_dir)
    return Path(__file__).resolve().parent.parent


class MockDataStore:
    """Async-safe store for seed tickets, orders, refund drafts, and injected faults."""

    def __init__(self, data_dir: Path | None = None) -> None:
        self._data_dir = data_dir or resolve_data_dir()
        self._lock = asyncio.Lock()
        self._tickets: dict[str, TicketRecord] = {}
        self._orders: dict[str, OrderRecord] = {}
        self._drafts_by_key: dict[tuple[str, str], RefundDraftResponse] = {}
        self._fault = FaultConfig()
        self.reload()

    def reload(self) -> None:
        """Load seed tickets and orders from JSON files and reset drafts/faults."""
        tickets_path = self._data_dir / "tickets.json"
        orders_path = self._data_dir / "orders.json"

        raw_tickets = json.loads(tickets_path.read_text(encoding="utf-8"))
        raw_orders = json.loads(orders_path.read_text(encoding="utf-8"))

        self._tickets = {
            item["ticket_id"]: TicketRecord.model_validate(item) for item in raw_tickets
        }
        self._orders = {item["order_id"]: OrderRecord.model_validate(item) for item in raw_orders}
        self._drafts_by_key.clear()
        self._fault = FaultConfig()

    def get_ticket(self, ticket_id: str) -> TicketRecord | None:
        """Return ticket by ID if present."""
        return self._tickets.get(ticket_id)

    def get_order(self, order_id: str) -> OrderRecord | None:
        """Return order by ID if present."""
        return self._orders.get(order_id)

    async def get_or_create_refund_draft(
        self,
        tenant_id: str,
        payload: RefundDraftRequest,
    ) -> tuple[RefundDraftResponse | None, str | None, int]:
        """Validate and idempotently create a refund draft.

        Returns `(draft, error_detail, status_code)`.
        """
        async with self._lock:
            order = self._orders.get(payload.order_id)
            if order is None:
                return None, f"Order '{payload.order_id}' not found.", 404

            if order.tenant_id != tenant_id:
                return None, "Forbidden: order belongs to another tenant.", 403

            key = (tenant_id, payload.idempotency_key)
            existing = self._drafts_by_key.get(key)
            if existing is not None:
                if (
                    existing.order_id != payload.order_id
                    or abs(existing.amount_usd - payload.amount_usd) > 1e-6
                ):
                    return (
                        None,
                        "Idempotency key already used with different refund parameters.",
                        409,
                    )
                return existing, None, 201

            if order.status == "refunded":
                return None, f"Order '{payload.order_id}' is already refunded.", 409

            if payload.amount_usd <= 0 or payload.amount_usd > order.amount_usd:
                return (
                    None,
                    (
                        f"Invalid refund amount {payload.amount_usd}: must be > 0 "
                        f"and <= {order.amount_usd}."
                    ),
                    422,
                )

            draft = RefundDraftResponse(
                draft_id=f"DRF-{uuid.uuid4().hex[:10].upper()}",
                order_id=order.order_id,
                tenant_id=tenant_id,
                amount_usd=round(payload.amount_usd, 2),
                reason=payload.reason,
                idempotency_key=payload.idempotency_key,
                status="drafted",
            )
            self._drafts_by_key[key] = draft
            return draft, None, 201

    def get_fault(self) -> FaultConfig:
        """Return active fault configuration."""
        return self._fault

    def set_fault(self, fault: FaultConfig) -> FaultConfig:
        """Update active fault configuration."""
        self._fault = fault
        return self._fault

    def clear_fault(self) -> FaultConfig:
        """Reset active fault configuration to no-op defaults."""
        self._fault = FaultConfig()
        return self._fault
