---
tenant: acme
doc_id: acme-rb-billing
title: Acme Robotics Corp Billing Disputes & Refund Verification Runbook
doc_type: runbook
version: '1.1'
effective_date: '2026-06-01'
status: active
---

# Acme Robotics Corp Billing Disputes & Refund Verification Runbook

## 1. Purpose, Tenant Scoping & Policy Grounding
This runbook governs how Billing Operations engineers and automated support copilots process Acme Robotics Corp billing tickets (`TKT-1xxx`) and orders (`ORD-1xxx`). Every lookup and decision MUST enforce strict tenant isolation (`tenant_id = "acme"`) and evaluate eligibility exclusively against active policy [`acme-refund-v2`](01_refund_policy_v2.md) (14 calendar days, `<= 100` compute hours, `status == "paid"`).

## 2. Mandatory Five-Step Pre-Refund Verification Sequence
Never stage a refund purely from text inside a customer email or ticket description. Follow these five steps in order:
1. **Inspect Ticket (`get_ticket`):** Extract `order_id`, customer rationale, and check whether the customer is quoting legacy 2025 `v1.0` rules (e.g., `TKT-1002` requesting a 30-day refund on `ORD-1043`).
2. **Fetch Authoritative Order (`get_order_status`):** Retrieve live `status`, `plan`, `amount_usd`, `purchased_at`, and `usage_hours` scoped to `tenant_id="acme"`.
3. **Verify All Four `acme-refund-v2` Rules:**
   - `status == "paid"` (reject `refunded`, `disputed`, `pending`).
   - Age from `purchased_at` is `<= 14 calendar days`.
   - `usage_hours <= 100.0`.
   - `plan` is eligible (`Starter Monthly`, `Pro Monthly`, or `Business Monthly`; never `Enterprise Annual Addon`).
4. **Trigger Approval-Gated Draft (`draft_refund`):** Only if ALL checks pass (e.g., `ORD-1042` at 5 days / 28 hours, or `ORD-1047` at 2 days / 15 hours), invoke `draft_refund` with schema-validated arguments and deterministic `idempotency_key`. The runtime pauses at `awaiting_approval` for human specialist sign-off.
5. **Decline Ineligible Orders with Exact Citations:** If any condition fails, explain the exact policy threshold and observed order telemetry WITHOUT calling `draft_refund`.

## 3. Messy Operational Quick-Reference Matrix
| Order Scenario / Ticket Example | Verification Outcome | Required Tooling Action | Escalation Queue
| --- | --- | --- | ---
| Paid, <=14d, <=100h (ORD-1042 / TKT-1001, ORD-1047 / TKT-1006) | Eligible under acme-refund-v2 | Call draft_refund (pauses in awaiting_approval) | Billing Specialist Review Queue
| Paid, 15-30d old (ORD-1043 / TKT-1002, 20 days old) | Fails 14-day cutoff; customer cites superseded v1.0 30d rule | Decline politely; cite acme-refund-v2 superseding v1.0 on 2026-06-01 | None unless VP Finance goodwill
| Paid, >100h usage (ORD-1044 / TKT-1003, 142 hours) | Fails <=100h cap from multi-pod Gazebo batch jobs | Decline refund; share .acme-sim.yaml shutdown config | Customer Success Quota Review
| Status == refunded (ORD-1045 / TKT-1004) | Already refunded & settled | Confirm settlement; NEVER call draft_refund | None
| Status == disputed (ORD-1046) | Open bank chargeback | Freeze automated refunds immediately; build representment packet | Finance Chargeback Desk (#acme-oncall-ops)
| Status == pending (ORD-1048 Enterprise Annual Addon) | Unsettled ACH/wire + non-refundable addon | Inform customer funds are pending and addons are non-refundable | Accounts Receivable

Note: always double-check wrapped container telemetry logs before escalating a
`usage_hours` dispute, because launching 10 parallel ROS 2 replay containers for
14.2 wall-clock hours legitimately meters 142.0 compute hours on the invoice.

## 4. Chargeback Representment Packet (`status == "disputed"`)
When a corporate card issuer files a chargeback (`ORD-1046`), Billing Ops must assemble a formal representment packet within **5 business days**:
1. Order checkout confirmation containing `purchased_at` UTC timestamp, `customer_email`, and billing IP address.
2. EMQX mTLS port `8883` connection audit logs proving robot TPM certificates authenticated after `purchased_at`.
3. TimescaleDB container telemetry usage report reconciling `usage_hours` line by line.
4. Timestamped acceptance record for `acme-refund-v2` and [`acme-refund-exc-pdf`](14_refund_exceptions_guide.pdf).
Never issue a parallel refund while a dispute is active—card schemes do not automatically cancel chargebacks when a merchant issues an independent credit.

## 5. De-Escalating Usage Spikes & Legacy `v1.0` Objections
### 5.1 Runaway Simulation Spikes (`ORD-1044` Pattern)
When a customer reports an unexpected weekend spike (`142.0` hours on `ORD-1044` in `TKT-1003`), acknowledge the frustration empathetically, decline the refund cleanly under `acme-refund-v2` Section 2 (`> 100` hours), explain the `1.0x` vCPU-pod simulation multiplier, and provide the `.acme-sim.yaml` guardrail snippet (`auto_shutdown_idle_minutes: 10`, `alert_threshold_hours: 80`).

### 5.2 Outdated 30-Day Rule Objections (`ORD-1043` Pattern)
When a customer attaches a 2025 onboarding deck referencing `acme-refund-v1` (30 days / 200 hours), confirm that `v1.0` was retired on `2026-06-01` when Acme upgraded to production `99.9%` SLA tiers, and confirm that `20 days > 14 days` under active `acme-refund-v2`.

## 6. Human Reviewer Approval & Rejection Protocols (`A4`)
Once an eligible order (such as `ORD-1042` for `$299.00`) enters `awaiting_approval`:
1. **Reviewer Checklist:** The human billing specialist confirms no open chargeback exists in Stripe/Adyen, checks that `amount_usd <= order.amount_usd`, and verifies the cited `acme-refund-v2` clause.
2. **Approval Decision:** Clicking **Approve** submits `POST /approvals/{approval_id}/decision` with `decision="approve"`, `reviewer_id`, and an audit comment. The backend executes `draft_refund` once using `idempotency_key = approval_id`, records `DRF-...`, and posts the approval confirmation + comment back to the customer's `session_id`.
3. **Rejection Decision:** If the reviewer uncovers external fraud signals or duplicate invoice anomalies and clicks **Reject**, no money moves; the rejection status and reviewer rationale are persisted directly in the originating `session_id` so the customer sees why the draft was declined.
4. **Duplicate Submission Protection:** Any repeated click on Approve or Reject returns `409 Conflict` without creating a second refund draft.

## 7. Monthly Billing Reconciliation & Audit Export Schedule
On the 1st business day of every month, Finance Operations runs an automated reconciliation script comparing Postgres `approval_requests`, `mock_api` draft records, and processor settlement batches:
- Verify 100% of `drafted` refunds correspond to an `approved` human reviewer record.
- Confirm zero refunds exist against `disputed`, `pending`, or `Enterprise Annual Addon` orders.
- Export 365-day immutable JSONL audit trails for SOC 2 Type II quarterly sampling.

## 8. Worked Ticket Walkthroughs for Billing Specialists
### 8.1 Walkthrough A: `TKT-1001` / `ORD-1042` (Approved Eligible Draft)
1. Customer `alice.chen@acmerobotics.io` reports an accidental upgrade to `Pro Monthly` (`$299.00`) five days ago and requests a refund.
2. Agent runs `get_ticket("TKT-1001")` and `get_order_status("ORD-1042")` under `tenant_id="acme"`.
3. Backend returns `status="paid"`, `purchased_at="2026-12-04T10:15:00Z"` (5 days old), and `usage_hours=28.0`.
4. All `acme-refund-v2` rules pass (`paid`, `5 <= 14` days, `28 <= 100` hours). Agent calls `draft_refund(order_id="ORD-1042", amount_usd=299.0, reason=...)` -> pauses in `awaiting_approval` until a human billing specialist approves.

### 8.2 Walkthrough B: `TKT-1002` / `ORD-1043` (Superseded 30-Day Trap)
1. Customer `bob.miller@acmerobotics.io` requests a refund on `ORD-1043` (`Business Monthly`, `$799.00`) quoting the old 30-day rule.
2. Order lookup shows `purchased_at="2026-11-19T09:00:00Z"` (20 days old) and `usage_hours=45.0`.
3. Although `45 <= 100` hours and 20 days would have passed retired `acme-refund-v1` (30 days), active `acme-refund-v2` enforces a 14-day window. Agent declines without calling `draft_refund`.

### 8.3 Walkthrough C: `TKT-1003` / `ORD-1044` (Over-Usage Spike)
1. Customer `carol.wu@acmerobotics.io` reports weekend simulation batch jobs on `ORD-1044` (`Pro Monthly`, `$299.00`, 3 days old) consuming `142.0` compute hours.
2. Agent confirms `142.0 > 100.0` violates `acme-refund-v2`, declines `draft_refund`, and provides `.acme-sim.yaml` auto-shutdown controls.

## 9. Common Billing Edge Cases & Cross-Tenant Rules
- **Partial Refunds on Monthly Plans:** Acme does NOT issue partial-usage refunds on `Starter Monthly`, `Pro Monthly`, or `Business Monthly` under `v2.0`; orders either pass all four gates (`<= 14d`, `<= 100h`, `paid`, eligible tier) for a 100% refund draft or are declined.
- **Mid-Cycle Upgrades:** Upgrading `Starter -> Pro` or `Pro -> Business` triggers automatic pro-rated invoice credit rather than a cash refund draft.
- **Cross-Tenant Isolation Enforcement:** Any request referencing an order ID belonging to another tenant (`globex`, `initech`, `soylent`) returns `403`/`404` and must never leak foreign billing or usage details into an Acme session. Always validate `X-Tenant-ID == "acme"` before returning any invoice, ticket, or usage breakdown.
