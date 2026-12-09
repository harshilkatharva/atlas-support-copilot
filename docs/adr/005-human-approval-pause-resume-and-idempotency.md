# ADR-005: Human Approval Pause/Resume & Idempotency

- **Status:** Accepted (User Confirmed + Updated per User Layer-2 Feedback)
- **Date:** 2026-12-09
- **Requirements Covered:** `A4`, `A7`, Business Rule Sec. 4

## Context
State-changing actions—specifically `draft_refund`—must require explicit human approval before executing against `mock_api`. A run must pause cleanly across stateless HTTP requests and resume idempotently once approved or rejected. Additionally, per user specification, when a run pauses, the user must still receive an informative answer plus clear notification that the refund/ticket action is currently under human review.

## Decision
Implement a **Postgres-backed Approval Checkpoint & Idempotent Resume** mechanism:

1. **Pre-Gate Validation (`A7`):**
   - Before entering the approval gate, the agent validates `draft_refund` arguments with Pydantic v2 (`tenant_id`, `order_id`, `amount_usd > 0`, `reason`). Malformed arguments are rejected immediately without creating an approval request.
2. **Pause & User-Facing Response (`A4` + User Layer-2 Requirement):**
   - Instead of executing `draft_refund`, the runtime inserts a row into `approval_requests` (`approval_id`, `tenant_id`, `session_id`, `request_id`, `tool_name='draft_refund'`, `tool_args_json`, `agent_state_json`, `idempotency_key`, `status='pending'`, `expires_at`).
   - The agent still generates a grounded `answer` from the retrieved KB policy + read-only tool results (e.g., confirming order status and policy eligibility with citations) and appends a clear human-review status notice, returning `status="awaiting_approval"` and `pending_action` (`approval_id`, `review_status="pending_human_review"`, `resume_endpoint="/approvals/{approval_id}/decision"`).
   - Over SSE (`C7`), the stream emits `token` chunks for the user-facing answer, an `approval_required` event with `pending_action`, and `done`.
3. **Atomic & Idempotent Resume (Decision + Description Returned to Session):**
   - A human reviewer calls `POST /approvals/{approval_id}/decision` (`tenant_id`, `decision: approve | reject`, `reviewer_id`, `description` / `comment`).
   - Postgres performs an atomic update: `UPDATE approval_requests SET status = :new_status, reviewed_by = :reviewer_id, review_comment = :description, reviewed_at = NOW() WHERE approval_id = :id AND tenant_id = :tenant_id AND status = 'pending' RETURNING *`.
   - Concurrent or duplicate `approve` calls return `409 Conflict` (or cached result) without re-running `draft_refund`.
   - On `approve`: restore `agent_state_json`, execute `draft_refund` via MCP passing `idempotency_key = approval_id`, run reflection (`A5`), persist a message into that exact `session_id` in Postgres `messages` containing the **human decision (`approved`), reviewer description, and refund confirmation**, and return `{ "approval_id", "session_id", "status": "completed", "decision": "approved", "description", "answer", "draft_id" }`.
   - On `reject`: persist a message into that exact `session_id` in Postgres `messages` containing the **human decision (`rejected`) and reviewer description**, record the audit row, and return `{ "approval_id", "session_id", "status": "rejected", "decision": "rejected", "description", "answer" }`. Both the session chat history (and Web UI) and the API response explicitly reflect the decision and description.

## Alternatives Considered
- **In-memory `asyncio.Future` holding HTTP connection open:** Fails on container restart, breaks multi-worker deployments, and hits HTTP client timeouts.
- **Returning bare `{ "status": "awaiting_approval" }` with empty `answer`:** Rejected per user requirement—leaves the end user without context on what was checked or that their ticket/refund is under human review.

## Consequences
- **Positive:** Survives restarts, prevents double-refund race conditions, enforces strict tenant scoping on approvals, and gives end users an immediate, transparent response while awaiting review.
- **Negative:** Requires persisting serialized `AgentState` in Postgres JSONB and exposing `/approvals/{approval_id}/decision`.
