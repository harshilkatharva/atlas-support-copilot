---
tenant: globex
doc_id: globex-refund-v1
title: Globex Enterprise Systems Legacy Refund Policy (v1.0 - Superseded)
doc_type: refund_policy
version: '1.0'
effective_date: '2025-03-01'
status: superseded
---

# Globex Enterprise Systems Legacy Refund Policy (v1.0 - SUPERSEDED)

> **SUPERSESSION WARNING:** This `v1.0` policy was **permanently superseded on 2026-08-01** by [`globex-refund-v2`](01_refund_policy_v2.md). Its 45-day window and 400-hour GPU cap are **RETIRED**. Never apply `v1.0` rules to current orders unless specifically comparing historical versions.

## 1. Historical 2025 Early-Cluster Adoption Terms
Between March 1, 2025 and July 31, 2026, Globex Enterprise Systems offered an extended **45-calendar-day** evaluation refund window and a **400 GPU compute-hour** ceiling while customers ported legacy MPI/Horovod training scripts onto Kubernetes `PyTorchJob` and Mellanox InfiniBand RDMA clusters. Because early NCCL 2.18 driver debugging frequently triggered long idle pod hangs prior to `GLX-NCCL-003` watchdog alerts, Northwind Cloud absorbed higher trial compute buffers during 2025.

## 2. Retired 2025 Plan Matrix vs. Current 2026 Standards
| Policy Dimension | Superseded v1.0 (2025-03-01) | Active v2.0 (2026-08-01+) |
| --- | --- | --- |
| Document Status | `superseded` | `active` |
| Standard Refund Window | 45 calendar days | **30 calendar days** |
| GPU Compute Usage Ceiling | <= 400 GPU hours | **<= 250 GPU hours** |
| Dedicated Pod Cancellation Notice | 7 calendar days | **15 calendar days** |
| Lustre Checkpoint Over-Retention | Exempt up to 50 TB | **Metered 0.1x/TB-hr > 10 TB** |
| Hang/Deadlock Credit Waiver | 1x/quarter automatic | **Removed (use `activeDeadlineSeconds`)** |
| Execution Gate | Manual TAM email | **Mandatory HITL Approval + Idempotency Key** |

## 3. Why the 45-Day / 400-Hour Policy Was Replaced
During Q1–Q2 2026, three recurring operational issues emerged under `globex-refund-v1`:
1. **Unbounded Trial Fine-Tuning:** Teams completed full multi-week foundation model fine-tuning runs consuming 380 GPU hours in 40 days, then requested 100% refunds on Day 43.
2. **Stalled InfiniBand Reservations:** A 7-day cancellation notice on dedicated 32-GPU InfiniBand slices left bare-metal pods idle between billing cycles, prompting the move to **15 calendar days** notice in `v2.0`.
3. **Uncontrolled Checkpoint Bloat:** Unlimited Lustre NVMe scratch retention during 45-day trials filled shared metadata servers across `us-west-2`.

To fund the August 2026 upgrade to **99.95% uptime** and **1-hour P1 TAM response** (`globex-sla-v2`), Northwind Cloud standardized refund limits at **30 calendar days** and **<= 250 GPU hours**.

## 4. Mandatory Copilot & TAM Handling of `v1.0` References
Long-standing Globex engineering leads occasionally reference 2025 procurement onboarding decks claiming "45 days and 400 hours" (for example, `TKT-2002` requesting a refund on 40-day-old `ORD-2002`). Support agents and copilots MUST:
1. Acknowledge that `globex-refund-v1` (effective `2025-03-01`) previously offered 45 days and 400 hours.
2. State explicitly that `globex-refund-v1` was **superseded on `2026-08-01`** by [`globex-refund-v2`](01_refund_policy_v2.md).
3. Enforce the active `v2.0` rules (**30 calendar days**, **<= 250 GPU hours**, `status == "paid"`).
4. Decline `draft_refund` for any order outside Day 30 or above 250 GPU hours—even if `ORD-2002` (`40` days, `180` hours) would have qualified in 2025.

## 5. Historical 2025 Deadlock Credit Policy (Retired)
Under `v1.0`, jobs stalled by `WorkNCCL` timeouts could request a manual "Deadlock Refund Waiver" from Technical Account Managers without proving whether the stall originated in InfiniBand hardware or starved PyTorch DataLoaders. Under `v2.0`, infrastructure outages are compensated exclusively via SLA invoice credits (`15%` or `30%` under `globex-sla-v2` and `globex-sla-credits-pdf`) backed by `ibstat` / `ib_write_bw` hardware diagnostics, while user-code DataLoader bottlenecks count normally toward `usage_hours`.

## 6. Historical Audit Retention & FAQ
### Q: Can any 2025 contract still invoke the 45-day rule?
No. All Globex Enterprise Systems workspaces transitioned onto `v2.0` Master Service Terms on `2026-08-01`. No open invoices from July 2026 remain within any 45-day window.

### Q: What happens if a customer claims their TAM promised 45 days verbally?
Only written amendments signed by Northwind Cloud Enterprise Legal override `globex-refund-v2`. Standard support tooling never applies `v1.0` rules and escalates disputed contract interpretations to `#globex-tam-bridge` for TAM review.

## 7. Detailed Archive of Retired 2025 Cluster Refund Workflows
During 2025, `globex-refund-v1` operated without automated `glx-meter-exporter` pod-hour reconciliation or Postgres-backed human-in-the-loop approval checkpoints. Instead, ML research leads emailed spreadsheets to their assigned Technical Account Manager (TAM), who manually issued refunds up to **45 calendar days** and **400 GPU hours** across `Starter`, `Pro`, `Growth`, and `Enterprise` tiers.

### 7.1 Retired 2025 Tier Thresholds (No Longer Valid)
| Retired 2025 Plan | Retired Refund Window | Retired GPU Cap | Retired Lustre Rule |
| --- | --- | --- | --- |
| Legacy Starter | 45 calendar days | <= 400 GPU hours | 5 TB exempt |
| Legacy Pro Spot | 45 calendar days | <= 400 GPU hours | 15 TB exempt |
| Legacy Growth IB | 45 calendar days | <= 400 GPU hours | 50 TB exempt |
| Legacy Enterprise | 45 calendar days | <= 400 GPU hours | 50 TB exempt; 7d notice |

### 7.2 Why Legacy 45-Day Arguments Fail Today (`ORD-2002` Pattern)
In `TKT-2002`, customer `irene.adler@globex.com` asks for a refund on `ORD-2002` (`Enterprise Monthly`, `$2,400.00`, purchased `2026-10-30`, 40 days old, `180.0` GPU hours), explicitly noting she believed Globex offered a 45-day window. Although `40 <= 45` days and `180 <= 400` hours would have satisfied retired `globex-refund-v1`, active `globex-refund-v2` (`effective_date: 2026-08-01`) caps refunds at **30 calendar days** and **<= 250 GPU hours**. Support engineers and AI copilots must politely explain the August 2026 policy update, cite `globex-refund-v2` superseding `globex-refund-v1`, and decline `draft_refund` without touching the billing backend.

### 7.3 Legacy 2025 Deadlock & InfiniBand Credit Audit Notes
During 2025, unverified `WorkNCCL` stalls were occasionally refunded as a goodwill gesture rather than diagnosed via `ibstat`, `ib_write_bw`, and `nccl-tests`. That practice masked application-level PyTorch DataLoader starvation bugs across customer jobs. Modern 2026 operations separate billing refunds (`globex-refund-v2`: 30d / 250h) from infrastructure availability credits (`globex-sla-v2`: 99.95% uptime, 15%/30% credits backed by `glx-diag` hardware traces).

## 8. Retired 2025 Transition Timeline & Support Escalation Rules
- **2025-03-01:** `globex-refund-v1` introduced (`45 days / <= 400 GPU hours`, `7-day` bare-metal notice).
- **2025-11-18:** Q4 cluster expansion exposes Lustre checkpoint bloat (`50 TB` free grace) and unguarded multi-week trial runs.
- **2026-08-01:** `globex-refund-v2` supersedes `v1.0`, tightening limits to **30 calendar days**, **<= 250 GPU hours**, `10 TB` free Lustre scratch (`0.1x/TB-hr` above 10 TB), and **15 calendar days** dedicated pod cancellation notice.

Whenever a customer references 2025 `v1.0` allowances (`45 days` or `400 hours`), copilots must clearly state that `globex-refund-v1` is `superseded` as of `2026-08-01` and evaluate live order fields strictly under `globex-refund-v2`—including checking `status == "paid"`, confirming `usage_hours <= 250`, and refusing `draft_refund` on 31+ day orders or over-usage accounts. Never issue manual exceptions or override `v2.0` gates inside automated tooling.

### 8.1 Side-by-Side Comparison of Worked Legacy Traps
- **40-Day Order (`ORD-2002`, `180` GPU hours):** Passes retired `v1.0` (`<= 45d`, `<= 400h`), FAILS active `v2.0` (`40 > 30` days). Result: **Decline refund**.
- **6-Day High-Usage Order (`ORD-2003`, `310` GPU hours):** Passes retired `v1.0` (`<= 400h`), FAILS active `v2.0` (`310 > 250` hours). Result: **Decline refund**.
- **17-Day Standard Order (`ORD-2001`, `95` GPU hours):** Passes both `v1.0` and active `v2.0` (`17 <= 30d`, `95 <= 250h`). Result: **Stage `draft_refund` for human review**.
- **2-Month-Old Dedicated Pod Notice:** If a dedicated 32-GPU bare-metal reservation is cancelled 10 days before renewal (instead of >= 15 days under `v2.0`), renewal proceeds for one final term before termination, whereas `v1.0` previously accepted 7-day notices.
