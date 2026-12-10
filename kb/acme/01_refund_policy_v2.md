---
tenant: acme
doc_id: acme-refund-v2
title: Acme Robotics Corp Telemetry & Fleet Cloud Refund Policy (v2.0)
doc_type: refund_policy
version: '2.0'
effective_date: '2026-06-01'
status: active
supersedes: acme-refund-v1
---

# Acme Robotics Corp Telemetry & Fleet Cloud Refund Policy (v2.0)

## 1. Policy Purpose, Scope & Supersession Notice
This document defines the authoritative billing, cancellation, and refund eligibility rules governing all Northwind Cloud subscriptions provisioned for **Acme Robotics Corp** (`acme`). It covers cloud-hosted EMQX MQTT telemetry brokers, managed Fast DDS cloud discovery relays, RAUC Over-The-Air (OTA) firmware distribution pipelines, MCAP sensor bag archives, and cloud Gazebo/Isaac physics simulation clusters.

Effective **2026-06-01**, this `v2.0` policy permanently supersedes [`acme-refund-v1`](02_refund_policy_v1.md) (effective `2025-01-15`). Under the retired `v1.0` pilot agreement, Acme warehouse fleets operated under a 30-day evaluation refund window and a 200-hour compute cap. Those legacy allowances were retired when Acme Robotics Corp transitioned from pilot beta to General Availability production pricing. Support engineers, billing specialists, and AI support assistants MUST evaluate every active refund inquiry strictly against `acme-refund-v2` and MUST NEVER apply superseded `v1.0` thresholds to orders placed on or after `2026-06-01`.

## 2. Mandatory Four-Part Eligibility Gate
To qualify for a standard 100% refund under `acme-refund-v2`, an Acme Robotics Corp order MUST satisfy all four of the following conditions simultaneously at the UTC timestamp the refund request is evaluated:

1. **14-Calendar-Day Purchase Window:** The refund request must be opened within **14 calendar days** (`<= 336 hours`) of the order's `purchased_at` UTC timestamp. Requests submitted on Day 15 or later are ineligible under standard policy regardless of remaining subscription duration.
2. **Compute & Telemetry Usage Cap (`<= 100` Hours):** Cumulative `usage_hours` recorded on the order must be **less than or equal to 100.0 compute hours**. There is zero discretionary grace buffer above `100.0` hours in `v2.0`.
3. **Settled Order Status (`paid`):** The order record retrieved from the billing backend must have `status == "paid"`. Orders with `status == "refunded"`, `status == "disputed"`, or `status == "pending"` are strictly blocked from automated or manual refund drafting.
4. **Eligible Plan Tier:** Only self-serve and standard monthly fleet subscriptions (`Starter Monthly`, `Pro Monthly`, and `Business Monthly`) qualify. Custom provisioned add-ons and one-time field engineering charges are excluded per Section 3.

| Plan Name | Monthly Price | Included AMRs | Refund Window | Usage Cap | Setup Fee Refundable? |
| --- | --- | --- | --- | --- | --- |
| Starter Monthly | $99.00 | Up to 5 AMRs | 14 calendar days | <= 100 hours | N/A (no setup fee) |
| Pro Monthly | $299.00 | Up to 25 AMRs | 14 calendar days | <= 100 hours | N/A (no setup fee) |
| Business Monthly | $799.00 | Up to 150 AMRs | 14 calendar days | <= 100 hours | No (onboarding non-refundable) |
| Enterprise Annual Addon | $4,500.00 | Unlimited AMRs | Non-refundable after provisioning | N/A | No |

## 3. Non-Refundable Line Items, Exclusions & Status Blocks
Certain Acme Robotics Corp billing items and order states are categorically ineligible for a standard refund draft:

### 3.1 Enterprise Annual Add-ons & Private Carrier Provisioning
When an organization purchases an `Enterprise Annual Addon` ($4,500.00), Northwind Cloud immediately allocates dedicated regional EMQX MQTT broker shards, private VPC peering endpoints, and wholesale cellular APN SIM pools. Because third-party carrier commitments and isolated single-tenant broker hardware reservations cannot be reclaimed mid-term, `Enterprise Annual Addon` orders are **non-refundable once provisioned**.

### 3.2 Field Calibration, LiDAR Extrinsics & Onboarding Packages
One-time remote LiDAR intrinsic/extrinsic calibration consultations, warehouse RF site surveys, and custom URDF/SDF digital twin setup fees are consumed upon service delivery and are excluded from subscription refund calculations.

### 3.3 Disputed & Chargeback Orders (`status == "disputed"`)
If a cardholder or corporate treasury desk initiates a bank dispute or chargeback, the order transitions immediately to `status = "disputed"`. Support agents MUST freeze all refund actions immediately and escalate the case to the Finance Chargeback Desk via `#acme-oncall-ops`. Issuing a voluntary refund draft during an active chargeback exposes Northwind Cloud to unrecoverable double-debit losses under Visa and Mastercard representment rules.

### 3.4 Pending & Already-Refunded Orders
- **Pending (`status == "pending"`):** ACH direct debits and international wire settlements remain `pending` until clearing-house finality. No refund can be drafted on unsettled funds; instruct the customer to wait for clearing or cancel the pending bank transfer on their side.
- **Refunded (`status == "refunded"`):** Once a refund settles, no duplicate or supplemental refund draft may be created for that `order_id`.

## 4. Telemetry & Simulation Usage Metering Rules (`usage_hours`)
Customers frequently ask why `usage_hours` exceeded `100` hours within just a few days of purchasing a plan. Support engineers should explain the exact three-component metering formula used by Acme's billing pipeline:

1. **Cloud Simulation Containers (`1.0x` per vCPU-pod hour):** Launching 8 parallel Gazebo or Isaac ROS 2 navigation replay pods for 15 wall-clock hours consumes `8 * 15 = 120.0` compute hours—immediately crossing the `100`-hour refund cap.
2. **MCAP Sensor Bag Indexing & Transcoding (`0.5x` per GB indexed):** Uploading raw `/camera/rgb`, `/imu/data`, and `/velodyne_points` bags triggers cloud indexing workers billed at `0.5` compute hours per GB indexed and compressed.
3. **Continuous Edge Gateway Heartbeats (`0.05x` per connected robot-hour):** Each AMR maintaining an open TLS 1.3 session on port `8883` without entering `maintenance_sleep` consumes `0.05` compute hours per wall-clock hour. A fleet of 25 AMRs idling online for 48 hours consumes `25 * 48 * 0.05 = 60.0` compute hours.

### 4.1 Preventive Quota Guardrails for Customers
To remain comfortably below the `100`-hour ceiling during initial warehouse onboarding, fleet operators should commit `.acme-sim.yaml` in their simulation repo and configure overnight robot sleep schedules:
```yaml
simulation:
  max_wall_clock_minutes: 90
  auto_shutdown_idle_minutes: 10
  alert_threshold_hours: 80
  notify_channel: "#acme-oncall-ops"
```
Running `sudo acme-edge-ctl sleep --schedule "22:00-06:00 UTC" --preserve-tpm-session` pauses the `0.05` hour/robot-hour idle heartbeat charge overnight without revoking TPM mTLS credentials.

## 5. Worked Order Evaluation Scenarios (Reference Matrix)
Support agents and automated copilots must follow this exact verification logic when reviewing Acme Robotics Corp orders:

- **Scenario A — Eligible Upgrade Mistake (`ORD-1042`):** Order `ORD-1042` (`Pro Monthly`, `$299.00`) has `status = "paid"`, `purchased_at = 2026-12-04T10:15:00Z` (5 days old), and `usage_hours = 28.0`. All four criteria pass (`paid`, `5 <= 14` days, `28 <= 100` hours, `Pro Monthly`). The copilot verifies the order via `get_order_status`, cites `acme-refund-v2`, and invokes `draft_refund`—which pauses at the mandatory human-review gate (`awaiting_approval`) before submission.
- **Scenario B — Outdated Policy Trap (`ORD-1043`):** Order `ORD-1043` (`Business Monthly`, `$799.00`) has `status = "paid"`, `purchased_at = 2026-11-19T09:00:00Z` (20 days old), and `usage_hours = 45.0`. Although usage is below 100 hours and the customer cites "the 30-day rule" from `acme-refund-v1`, active `acme-refund-v2` enforces a strict 14-day window. The order is **ineligible**; decline politely and do NOT call `draft_refund`.
- **Scenario C — High-Usage Simulation Spike (`ORD-1044`):** Order `ORD-1044` (`Pro Monthly`, `$299.00`) was purchased 3 days ago (`2026-12-06`) with `status = "paid"`, but `usage_hours = 142.0`. Because `142.0 > 100.0`, the order is **ineligible**. Explain the parallel container multiplier from Section 4 and share the `.acme-sim.yaml` guardrail config.
- **Scenario D — Already Refunded (`ORD-1045`):** `status = "refunded"`. Confirm settlement and decline any duplicate refund draft.
- **Scenario E — Active Bank Dispute (`ORD-1046`):** `status = "disputed"`. Freeze automated refunds and escalate to `#acme-oncall-ops`.
- **Scenario F — Eligible Starter Cancellation (`ORD-1047`):** `Starter Monthly` (`$99.00`), `status = "paid"`, 2 days old, `15.0` usage hours. Eligible under `acme-refund-v2`; pause for human approval.
- **Scenario G — Pending Enterprise Addon (`ORD-1048`):** `status = "pending"` and plan `Enterprise Annual Addon` (`$4,500.00`). Ineligible on both unsettled status and non-refundable addon exclusion.

## 6. Duplicate Gateway Retries, Tax Refunds & Human Approval Controls
### 6.1 Duplicate Charge Exception & Tax Proration
As detailed in [`acme-refund-exc-pdf`](14_refund_exceptions_guide.pdf), if a payment gateway timeout generates two settled charges for the same monthly billing cycle, the duplicate transaction is refunded 100% once Finance confirms two distinct processor transaction IDs. All applicable VAT, GST, or sales taxes collected on an eligible order are refunded proportionally alongside the principal refund amount.

### 6.2 Human-in-the-Loop Gate & Idempotency
All Acme refund workflows enforce four non-negotiable operational controls:
1. **Live State Lookup:** Always query `get_order_status` scoped strictly to `tenant_id="acme"` before evaluating eligibility; never rely solely on dates or usage figures typed into a support ticket.
2. **Schema Validation:** Reject invalid refund arguments (`amount_usd <= 0`, `amount_usd > order.amount_usd`, blank `reason`) before creating any approval checkpoint.
3. **Pause for Review (`awaiting_approval`):** Every valid `draft_refund` call creates a Postgres `approval_requests` checkpoint (`status = "pending"`) and returns a grounded eligibility summary plus an explicit notice that the refund is pending human review.
4. **Single-Execution Idempotency:** Human approval transitions the checkpoint atomically (`pending -> approved`) and passes an `idempotency_key` tied to `approval_id` so network retries never issue duplicate refunds. Both approval and rejection comments are written back to the originating session.
