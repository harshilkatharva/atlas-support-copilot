"""Storage protocol for tenant-scoped human approval checkpoints."""

from __future__ import annotations

from typing import Literal, Protocol, runtime_checkable

from agent.approvals.models import ApprovalRecord


@runtime_checkable
class ApprovalStoreProtocol(Protocol):
    """Abstract store contract supporting in-memory and PostgreSQL RLS backends."""

    async def create_checkpoint(self, record: ApprovalRecord) -> ApprovalRecord:
        """Persist a new `pending` approval checkpoint scoped by `record.tenant_id`."""
        ...

    async def get_checkpoint(self, tenant_id: str, approval_id: str) -> ApprovalRecord | None:
        """Return the approval checkpoint for `(tenant_id, approval_id)` or `None`."""
        ...

    async def claim_pending_decision(
        self,
        *,
        tenant_id: str,
        approval_id: str,
        target_status: Literal["executing", "approved", "rejected"],
        reviewer_id: str,
        decision_comment: str,
    ) -> ApprovalRecord:
        """Atomically transition a claimable checkpoint (`pending`/`execution_failed`) or raise 404/409."""
        ...

    async def record_execution_result(
        self,
        *,
        tenant_id: str,
        approval_id: str,
        draft_id: str | None,
        status: Literal["approved", "execution_failed", "pending"] = "approved",
    ) -> ApprovalRecord:
        """Persist `draft_id` and finalized/failed status on a claimed checkpoint."""
        ...

    async def list_pending(
        self,
        tenant_id: str,
        *,
        session_id: str | None = None,
    ) -> list[ApprovalRecord]:
        """List pending approval checkpoints owned by `tenant_id`."""
        ...


__all__ = ["ApprovalStoreProtocol"]
