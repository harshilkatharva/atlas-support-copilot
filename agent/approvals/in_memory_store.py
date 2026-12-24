"""Thread-safe / asyncio-atomic in-memory approval store for unit tests and local runs."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Literal

from agent.approvals.models import ApprovalRecord
from gateway.exceptions import ApprovalConflictError, ApprovalNotFoundError, TenantIsolationError


def _clean_tenant(tenant_id: str) -> str:
    clean = tenant_id.strip()
    if not clean:
        raise TenantIsolationError("tenant_id must be a non-empty string.")
    return clean


class InMemoryApprovalStore:
    """In-memory implementation of `ApprovalStoreProtocol` with atomic claim locking."""

    def __init__(self) -> None:
        self._records: dict[tuple[str, str], ApprovalRecord] = {}
        self._lock = asyncio.Lock()

    async def create_checkpoint(self, record: ApprovalRecord) -> ApprovalRecord:
        tenant = _clean_tenant(record.tenant_id)
        async with self._lock:
            stored = record.model_copy(deep=True, update={"tenant_id": tenant})
            self._records[(tenant, stored.approval_id)] = stored
            return stored.model_copy(deep=True)

    async def get_checkpoint(self, tenant_id: str, approval_id: str) -> ApprovalRecord | None:
        tenant = _clean_tenant(tenant_id)
        async with self._lock:
            record = self._records.get((tenant, approval_id))
            return record.model_copy(deep=True) if record is not None else None

    async def claim_pending_decision(
        self,
        *,
        tenant_id: str,
        approval_id: str,
        target_status: Literal["executing", "approved", "rejected"],
        reviewer_id: str,
        decision_comment: str,
    ) -> ApprovalRecord:
        tenant = _clean_tenant(tenant_id)
        async with self._lock:
            record = self._records.get((tenant, approval_id))
            if record is None:
                raise ApprovalNotFoundError(approval_id)
            if record.status not in {"pending", "execution_failed"}:
                raise ApprovalConflictError(approval_id, current_status=record.status)

            updated = record.model_copy(
                deep=True,
                update={
                    "status": target_status,
                    "reviewer_id": reviewer_id,
                    "decision_comment": decision_comment,
                    "decided_at": datetime.now(UTC),
                },
            )
            self._records[(tenant, approval_id)] = updated
            return updated.model_copy(deep=True)

    async def record_execution_result(
        self,
        *,
        tenant_id: str,
        approval_id: str,
        draft_id: str | None,
        status: Literal["approved", "execution_failed", "pending"] = "approved",
    ) -> ApprovalRecord:
        tenant = _clean_tenant(tenant_id)
        async with self._lock:
            record = self._records.get((tenant, approval_id))
            if record is None:
                raise ApprovalNotFoundError(approval_id)
            updated = record.model_copy(deep=True, update={"draft_id": draft_id, "status": status})
            self._records[(tenant, approval_id)] = updated
            return updated.model_copy(deep=True)

    async def list_pending(
        self,
        tenant_id: str,
        *,
        session_id: str | None = None,
    ) -> list[ApprovalRecord]:
        tenant = _clean_tenant(tenant_id)
        async with self._lock:
            items = [
                rec.model_copy(deep=True)
                for (rec_tenant, _), rec in self._records.items()
                if rec_tenant == tenant
                and rec.status in {"pending", "execution_failed"}
                and (session_id is None or rec.session_id == session_id)
            ]
        items.sort(key=lambda r: r.created_at, reverse=True)
        return items


__all__ = ["InMemoryApprovalStore"]
