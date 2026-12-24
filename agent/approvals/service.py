"""Orchestration service for human approval checkpoint creation, decision, and pinning."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

from agent.approvals.models import ApprovalDecisionResponse, ApprovalRecord
from agent.approvals.protocol import ApprovalStoreProtocol
from gateway.exceptions import ToolValidationError
from gateway.observability import ObservabilityEvent, get_logger, safe_log
from mcp_server.client import MCPToolCallResult, MCPToolClient
from mcp_server.schemas import DraftRefundArgs, validate_tool_arguments

_logger = get_logger("atlas.agent.approvals")


class ApprovalService:
    """Manages approval checkpoints, atomic claims, idempotent `draft_refund`, and pinning."""

    def __init__(
        self,
        *,
        store: ApprovalStoreProtocol,
        mcp_client: MCPToolClient,
        memory_manager: Any = None,
    ) -> None:
        self.store = store
        self.mcp_client = mcp_client
        self.memory_manager = memory_manager

    async def create_checkpoint(
        self,
        *,
        tenant_id: str,
        session_id: str,
        request_id: str,
        tool_args: dict[str, Any],
        agent_state: dict[str, Any] | None = None,
    ) -> ApprovalRecord:
        """Validate `draft_refund` args and persist a `pending` tenant-scoped checkpoint."""
        clean_tenant = tenant_id.strip()
        normalized_args = dict(tool_args)
        normalized_args.setdefault("tenant_id", clean_tenant)
        validated = validate_tool_arguments(
            "draft_refund",
            normalized_args,
            expected_tenant_id=clean_tenant,
        )
        assert isinstance(validated, DraftRefundArgs)

        approval_id = f"appr-{uuid4().hex[:16]}"
        sanitized_args = {
            "tenant_id": validated.tenant_id,
            "order_id": validated.order_id,
            "amount_usd": validated.amount_usd,
            "reason": validated.reason,
        }
        record = ApprovalRecord(
            approval_id=approval_id,
            tenant_id=clean_tenant,
            session_id=session_id.strip() or "default",
            request_id=request_id,
            tool_name="draft_refund",
            tool_args=sanitized_args,
            idempotency_key=approval_id,
            status="pending",
            agent_state=dict(agent_state or {}),
        )
        stored = await self.store.create_checkpoint(record)
        safe_log(
            _logger,
            logging.INFO,
            "Created pending human approval checkpoint",
            event=ObservabilityEvent.APPROVAL_CREATED,
            request_id=request_id,
            tenant_id=clean_tenant,
            session_id=stored.session_id,
            approval_id=stored.approval_id,
            tool_name=stored.tool_name,
        )
        return stored

    async def list_pending(
        self,
        tenant_id: str,
        *,
        session_id: str | None = None,
    ) -> list[ApprovalRecord]:
        """List pending approvals for `tenant_id` (optionally filtered by `session_id`)."""
        return await self.store.list_pending(tenant_id, session_id=session_id)

    async def decide(
        self,
        *,
        tenant_id: str,
        approval_id: str,
        decision: Literal["approve", "reject"],
        reviewer_id: str,
        description: str,
    ) -> ApprovalDecisionResponse:
        """Atomically approve or reject a checkpoint, executing `draft_refund` once if approved."""
        clean_reviewer = reviewer_id.strip()
        clean_desc = description.strip()
        if not clean_reviewer or not clean_desc:
            raise ToolValidationError("reviewer_id and description must be non-empty.")

        final_decision: Literal["approved", "rejected"] = (
            "approved" if decision == "approve" else "rejected"
        )
        claim_status: Literal["executing", "rejected"] = (
            "executing" if final_decision == "approved" else "rejected"
        )
        claimed = await self.store.claim_pending_decision(
            tenant_id=tenant_id,
            approval_id=approval_id,
            target_status=claim_status,
            reviewer_id=clean_reviewer,
            decision_comment=clean_desc,
        )

        decided_at = claimed.decided_at or datetime.now(UTC)
        draft_id: str | None = None
        tool_output: dict[str, Any] | None = None

        if final_decision == "approved":
            call_args = {
                **claimed.tool_args,
                "tenant_id": claimed.tenant_id,
                "idempotency_key": claimed.idempotency_key,
            }
            try:
                call_result = await self.mcp_client.call_tool("draft_refund", call_args)
                if isinstance(call_result, MCPToolCallResult):
                    tool_output = dict(call_result.data)
                else:
                    tool_output = dict(call_result)
                raw_draft = tool_output.get("draft_id")
                if not raw_draft and isinstance(tool_output.get("data"), dict):
                    raw_draft = tool_output["data"].get("draft_id")
                draft_id = str(raw_draft) if raw_draft else None
                await self.store.record_execution_result(
                    tenant_id=claimed.tenant_id,
                    approval_id=claimed.approval_id,
                    draft_id=draft_id,
                    status="approved",
                )
            except Exception:
                try:
                    await self.store.record_execution_result(
                        tenant_id=claimed.tenant_id,
                        approval_id=claimed.approval_id,
                        draft_id=None,
                        status="execution_failed",
                    )
                except Exception:
                    safe_log(
                        _logger,
                        logging.WARNING,
                        "Failed to mark approval checkpoint as execution_failed after tool error",
                        event=ObservabilityEvent.APPROVAL_DECIDED,
                        request_id=claimed.request_id,
                        tenant_id=claimed.tenant_id,
                        approval_id=claimed.approval_id,
                    )
                raise

        await self._pin_decision_to_session(
            tenant_id=claimed.tenant_id,
            session_id=claimed.session_id,
            approval_id=claimed.approval_id,
            decision=final_decision,
            reviewer_id=clean_reviewer,
            description=clean_desc,
            draft_id=draft_id,
        )

        safe_log(
            _logger,
            logging.INFO,
            f"Finalized approval checkpoint decision={final_decision}",
            event=ObservabilityEvent.APPROVAL_DECIDED,
            request_id=claimed.request_id,
            tenant_id=claimed.tenant_id,
            session_id=claimed.session_id,
            approval_id=claimed.approval_id,
            decision=final_decision,
            reviewer_id=clean_reviewer,
            draft_id=draft_id,
        )

        return ApprovalDecisionResponse(
            approval_id=claimed.approval_id,
            tenant_id=claimed.tenant_id,
            session_id=claimed.session_id,
            status="completed" if final_decision == "approved" else "rejected",
            decision=final_decision,
            reviewer_id=clean_reviewer,
            description=clean_desc,
            draft_id=draft_id,
            tool_output=tool_output,
            decided_at=decided_at,
        )

    async def _pin_decision_to_session(
        self,
        *,
        tenant_id: str,
        session_id: str,
        approval_id: str,
        decision: Literal["approved", "rejected"],
        reviewer_id: str,
        description: str,
        draft_id: str | None,
    ) -> None:
        if self.memory_manager is None:
            return
        draft_clause = f", draft_id={draft_id}" if draft_id else ""
        content = (
            f"Human approval decision: {decision} by {reviewer_id} "
            f"(approval_id={approval_id}{draft_clause}). Reviewer note: {description}"
        )
        await self.memory_manager.add_message(
            tenant_id,
            session_id,
            role="assistant",
            content=content,
            pinned=True,
            metadata={
                "approval_id": approval_id,
                "decision": decision,
                "reviewer_id": reviewer_id,
                "draft_id": draft_id,
            },
        )


__all__ = ["ApprovalService"]
