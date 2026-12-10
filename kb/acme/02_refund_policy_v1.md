---
tenant: acme
doc_id: acme-refund-v1
title: Acme Robotics Corp Legacy Refund Policy (v1.0 - Superseded)
doc_type: refund_policy
version: '1.0'
effective_date: '2025-01-15'
status: superseded
---

# Acme Robotics Corp Legacy Refund Policy (v1.0 - SUPERSEDED)

> **SUPERSESSION WARNING:** This `v1.0` policy was **permanently superseded on 2026-06-01** by [`acme-refund-v2`](01_refund_policy_v2.md). Its 30-day refund window and 200-hour usage cap are **NO LONGER VALID**. Never apply these retired thresholds to current orders unless explicitly generating a historical policy comparison.

## 1. Historical 2025 Pilot Rollout Framework
During Acme Robotics Corp's initial 2025 warehouse robotics pilot program (January 15, 2025 through May 31, 2026), Northwind Cloud offered extended evaluation terms designed to support early ROS 2 Humble to ROS 2 Jazzy container migrations across pilot fulfillment centers. Under that 2025 pilot framework, customer organizations could request full refunds up to **30 calendar days** after invoice settlement provided cumulative cloud simulation and telemetry consumption remained at or below **200 compute hours**.

Because warehouse engineering teams were simultaneously calibrating custom solid-state LiDAR drivers, tuning Nav2 AMCL localization parameters, and testing early `ros2_mqtt_bridge` prototypes over crowded 2.4 GHz industrial Wi-Fi, Northwind Cloud intentionally absorbed higher trial compute overhead during 2025. Upon graduating from early-access pilot status to General Availability production pricing on `2026-06-01`, Acme Robotics Corp transitioned to production SLA tiers (`99.9%` uptime, `4-hour` P1 response) paired with tightened `v2.0` refund rules (`14 calendar days`, `<= 100 compute hours`).

## 2. Retired 2025 Plan Eligibility Matrix
| Legacy 2025 Plan | Retired Window | Retired Usage Cap | Retired Proration Rule | Retired Setup Waiver |
| --- | --- | --- | --- | --- |
| Pilot Starter | 30 calendar days | <= 200 compute hours | 100% refund within 30 days | No setup fee |
| Pilot Pro | 30 calendar days | <= 200 compute hours | 100% refund within 30 days | No setup fee |
| Pilot Business | 30 calendar days | <= 200 compute hours | 100% <= 15d; 50% days 16–30 | Waived up to 2 sites |
| Pilot Enterprise | Custom SOW | <= 500 compute hours | Account Executive sign-off | Custom hardware pool |

Notice three critical legacy provisions that frequently trigger customer confusion in 2026 support queues:
1. `Pilot Pro` and `Pilot Starter` previously allowed 30-day full refunds up to 200 compute hours.
2. `Pilot Business` previously allowed a 50% partial prorated refund between Day 16 and Day 30 when usage remained under 200 hours.
3. `Pilot Enterprise` accounts could request ad-hoc AE discretionary credits up to 500 simulation hours during warehouse commissioning.

All three provisions were permanently eliminated when `acme-refund-v2` took effect on `2026-06-01`.

## 3. Retired Simulation Runaway Waiver & Beta Grace Clauses
Under `v1.0`, Acme engineering teams experiencing accidental Gazebo or Isaac Sim multi-robot physics loops could invoke a once-per-quarter "Simulation Runaway Waiver" covering up to `200` hours of unintended container runtime. During Q4 2025, unguarded overnight batch physics sweeps accounted for over 68% of manual billing adjustments and created unpredictable GPU/CPU reservation costs for Northwind Cloud.

In Q2 2026, Northwind Cloud replaced post-hoc runaway waivers with proactive telemetry guardrails:
- Real-time webhook and Slack notifications at **80% quota consumption** (`alert_threshold_hours` in `.acme-sim.yaml`).
- Built-in container idle watchdog (`auto_shutdown_idle_minutes`) terminating stalled ROS 2 replay pods after 10 minutes of zero topic throughput.
- Scheduled overnight fleet sleep (`acme-edge-ctl sleep`) suspending the `0.05` hour/robot-hour heartbeat meter while preserving TPM mTLS session state.

Accordingly, `acme-refund-v2` lowered the standard refund usage cap from `200` compute hours to `100` compute hours and eliminated post-hoc runaway simulation waivers across all plans.

## 4. Why `v1.0` Remains Archived & Mandatory Agent Handling Rules
Corporate financial audit controls and multi-year SOC 2 evidence retention require preserving retired policy artifacts in read-only knowledge repositories so historical 2025 ledger adjustments remain explainable. However, long-tenured customer administrators occasionally attach outdated 2025 PDF printouts, procurement handbooks, or internal Confluence wiki pages quoting "30 days and 200 hours" when opening support tickets (for example, `TKT-1002` requesting a refund on 20-day-old order `ORD-1043`).

When responding to any Acme ticket referencing `v1.0` rules, support engineers and automated copilots MUST follow this exact four-step communication protocol:
1. Explicitly acknowledge that the 30-day / 200-hour policy existed under historical `acme-refund-v1` (effective `2025-01-15`).
2. State clearly that `acme-refund-v1` was **permanently superseded on `2026-06-01`** by active [`acme-refund-v2`](01_refund_policy_v2.md).
3. Evaluate the customer's live order strictly against active `v2.0` rules (**14 calendar days**, **<= 100 compute hours**, `status == "paid"`).
4. Refuse `draft_refund` for any order outside the 14-day window or above 100 hours, and provide `.acme-sim.yaml` guardrail examples if runaway simulation consumption caused the disqualification.

## 5. Side-by-Side Policy Evolution (`v1.0` vs. `v2.0`)
| Control Dimension | Legacy 2025 (`acme-refund-v1`) | Active 2026 (`acme-refund-v2`) |
| --- | --- | --- |
| Effective Date | 2025-01-15 | 2026-06-01 |
| Document Status | `superseded` | `active` |
| Standard Refund Window | 30 calendar days | **14 calendar days** |
| Usage Ceiling | <= 200 compute hours | **<= 100 compute hours** |
| Partial Days 16–30 Proration | 50% on Pilot Business | **None (hard cutoff at Day 14)** |
| Runaway Sim Waiver | 1x/quarter up to 200h | **Removed (replaced by 80% alerts)** |
| Enterprise Addon Eligibility | Case-by-case AE review | **Non-refundable after provisioning** |
| Execution & Approval Gate | Manual spreadsheet CSV | **Mandatory HITL Approval + Idempotency Key** |

## 6. Historical 2025 Billing Incident Case Studies & Audit Transition
During 2025, support specialists processed `v1.0` refunds manually via weekly CSV exports uploaded to the payment processor without per-request idempotency keys or database-backed approval checkpoints. Two operational incidents in late 2025 drove the architectural redesign in `v2.0`:
- **October 2025 Double-Refund Replay:** A network timeout during CSV batch submission caused four Pilot Pro accounts to be credited twice before Finance noticed the discrepancy during month-end reconciliation.
- **November 2025 Disputed Chargeback Overlap:** A Pilot Business customer received a manual `v1.0` 50% Day-22 refund three hours after their corporate card issuer opened a chargeback, resulting in an unrecoverable double payout.

To close both loopholes permanently, `acme-refund-v2` and [`acme-rb-billing`](06_runbook_billing_disputes.md) enforce automated `status == "paid"` verification, explicit blocking of `disputed`/`pending`/`refunded` orders, mandatory human-in-the-loop approval gates (`awaiting_approval`), and deterministic `idempotency_key` tracking bound to every `approval_id`.

## 7. Historical Migration FAQ (2025 -> 2026 Transition)
### Q: Do any orders placed under `v1.0` prior to June 1, 2026 remain open for refund?
No. Even under the retired 30-day rule, every invoice billed on or before May 31, 2026 aged past Day 30 by June 30, 2026. Zero `v1.0`-governed orders remain within any active refund window.

### Q: Why did `v2.0` reduce the usage limit from 200 hours to 100 hours at the same time it upgraded the SLA?
In 2025, `v1.0` bundled slow single-AZ simulation workers that took roughly twice as long to index MCAP sensor bags. When Northwind Cloud upgraded Acme to high-throughput NVMe simulation pods and multi-AZ brokers in June 2026, equivalent onboarding validation tests required less than half the wall-clock compute hours—making 100 hours generous for genuine evaluation while curbing production workload abuse under trial refunds.

### Q: Can a Customer Success Manager override `v2.0` and honor the 30-day window for a strategic account?
No automated agent, support engineer, or CSM may override `acme-refund-v2` inside refund tooling. Any extraordinary commercial exception requires written VP Finance sign-off as a manual invoice credit memorandum outside `draft_refund`.
