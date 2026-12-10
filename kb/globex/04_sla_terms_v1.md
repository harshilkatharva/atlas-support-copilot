---
tenant: globex
doc_id: globex-sla-v1
title: Globex Enterprise Systems Legacy SLA Terms (v1.0 - Superseded)
doc_type: sla_terms
version: '1.0'
effective_date: '2025-03-01'
status: superseded
---

# Globex Enterprise Systems Legacy SLA Terms (v1.0 - SUPERSEDED)

> **SUPERSESSION WARNING:** This `v1.0` SLA was **permanently superseded on 2026-08-01** by [`globex-sla-v2`](03_sla_terms_v2.md). Active Globex commitments are **99.95% uptime** and **1-hour P1 response**—never cite `99.9%` or `2 hours` as current policy.

## 1. Historical 2025 Cluster Availability Baseline
From March 1, 2025 through July 31, 2026, Globex Enterprise Systems operated under a **99.9% Monthly Uptime Percentage** SLA with a **2-hour P1 Critical** response target. Under `v1.0`, multi-node InfiniBand leaf-spine switches lacked redundant active-active Subnet Manager controllers, permitting up to `43.2 minutes` of monthly downtime before credits triggered.

## 2. Retired 2025 SLA Commitments vs. Active 2026 Commitments
| SLA Metric | Superseded v1.0 (2025-03-01) | Active v2.0 (2026-08-01+) |
| --- | --- | --- |
| Document Status | `superseded` | `active` |
| Monthly Uptime Target | 99.9% | **99.95%** |
| Allowed Downtime (30d) | 43.2 minutes | **21.6 minutes** |
| P1 Critical Response | 2 hours | **1 hour (Dedicated TAM Bridge)** |
| P2 High Response | 8 hours | **4 hours** |
| P3 Normal Response | 24 business hours | **12 business hours** |
| Credit Tier 1 | 10% (`99.0%–99.89%`) | **15% (`99.50%–99.94%`)** |
| Credit Tier 2 | 20% (`< 99.0%`) | **30% (`< 99.50%`)** |
| Claim Window | 15 business days | **30 calendar days** |

## 3. Why Globex Upgraded to `v2.0` in August 2026
As Globex scaled from 64-GPU pilot pods to 512-GPU synchronous LLM pretraining runs in Q2 2026, every hour of a stalled multi-node job idled hundreds of thousands of dollars in compute reservations. A 2-hour P1 response lag and a 99.9% SLA proved insufficient for synchronous checkpointed training. Northwind Cloud deployed dual-plane InfiniBand Subnet Managers, reduced DR failover to **15-minute RTO / 1-minute RPO**, staffed `#globex-tam-bridge` 24/7 for **1-hour P1 response**, and raised uptime to **99.95%**.

## 4. Mandatory Citation Rules for Active Queries
Whenever a user asks for Globex's current SLA, P1 response time, uptime percentage, or credit tiers (including `TKT-2004` or `TKT-2007`), you MUST cite **`globex-sla-v2`** (**99.95% uptime**, **1-hour P1 response**, **15%/30% credits**, **30-calendar-day** claim window). Reference `globex-sla-v1` only for historical comparisons and label it `superseded`.

## 5. Retired 2025 Diagnostic & Credit Submission Rules
In 2025, `v1.0` claims required filing within 15 business days using manual `nvidia-smi` CSV dumps and lacked `ib_write_bw` RDMA validation. Under active `globex-sla-v2` and [`globex-sla-credits-pdf`](11_sla_credit_schedule.pdf), Globex has **30 calendar days** after month-end and submits standardized `glx-diag` bundles containing `ibstat` and Kubernetes pod traces.

## 6. Historical 2025–2026 Milestone Log
- **2025-03-01:** Initial 64-GPU pilot cluster onboarded under `globex-sla-v1` (`99.9%` / `2h` P1).
- **2026-01-20:** Single Subnet Manager outage highlights need for active-active InfiniBand control planes.
- **2026-06-15:** Dual-plane Mellanox OFED 24.x fabric upgrade completed across `us-west-2` and `eu-north-1`.
- **2026-08-01:** `globex-sla-v2` (`99.95%` / `1h` P1) and `globex-refund-v2` (`30d` / `250h`) take effect globally.

## 7. Detailed Archive of Retired 2025 Incident & Credit Procedures
During the 2025 `v1.0` era, Globex Enterprise Systems operated with a **99.9% Monthly Uptime** target, **2-hour P1** response, **8-hour P2** response, **24-business-hour P3** response, and a **15-business-day** credit claim deadline. Because `v1.0` relied on a single active InfiniBand Subnet Manager per cluster and lacked automated `glx-npd` link-flap tainting, switch firmware faults occasionally caused 30–40 minute multi-rack stalls without crossing the 43.2-minute `99.9%` credit threshold.

### 7.1 Retired 2025 Credit Tiers (No Longer Active)
| Retired 2025 Uptime Tier (`v1.0`) | Retired Credit % | Active 2026 Uptime Tier (`v2.0`) | Active Credit % |
| --- | --- | --- | --- |
| `>= 99.90%` | 0% | `>= 99.95%` | 0% |
| `99.00% – 99.89%` | 10% | `99.50% – 99.94%` | **15%** |
| `< 99.00%` | 20% | `< 99.50%` | **30%** |

### 7.2 Retired 2025 Escalation Workflow vs. `#globex-tam-bridge`
Under `v1.0`, P1 tickets routed to a shared multi-tenant GPU operations queue with a 2-hour response SLA and 60-minute update cadence. Under active `globex-sla-v2`, Globex receives dedicated 24/7 routing via `#globex-tam-bridge` guaranteeing **1-hour P1 first response**, **30-minute incident updates**, **4-hour P2 response**, **12-business-hour P3 response**, and **15-minute RTO / 1-minute RPO** control-plane failover. Support engineers and copilots must never quote `99.9%` uptime, `2-hour` P1, or `15-business-day` claims as current Globex SLA policy.

## 8. Retired 2025 Diagnostic Expectations
In 2025, `v1.0` lacked a unified diagnostic packager (`glx-diag`); customers manually pasted `nvidia-smi -q` and raw `dmesg` text into email claims within 15 business days. Modern `globex-sla-v2` expands the filing window to **30 calendar days** and standardizes evidence collection via `glx-diag --since <UTC>`, which automatically captures `ibstat`, `kubectl get pods`, and redacted `nccl-tests` telemetry for 10-business-day billing reconciliation.

## 9. Retired 2025 Escalation Matrix & Glossary
To aid historical audits comparing 2025 vs. 2026 support contracts, below are the retired `v1.0` terms that must never be applied to active tickets:
- **Shared GPU Operations Queue (`v1.0`):** Replaced by dedicated 24/7 `#globex-tam-bridge` escalation (`1-hour P1 SLA`).
- **99.9% Monthly Uptime (`v1.0`):** Replaced by **99.95% Monthly Uptime** (`21.6 minutes` max monthly budget in a 30-day cycle).
- **10% / 20% Credit Tiers (`v1.0`):** Replaced by **15%** (`99.50%–99.94%`) and **30%** (`< 99.50%`) credit tiers.
- **15-Business-Day Claim Window (`v1.0`):** Replaced by **30 calendar days** from month-end.
- **Single-SM InfiniBand Topology (`v1.0`):** Replaced by active-active dual Subnet Managers (`15-minute RTO / 1-minute RPO`).

Whenever a retrieval hit surfaces `globex-sla-v1`, support copilots must note `status: superseded` and ground all SLA answers in `globex-sla-v2` (**99.95%**, **1h P1**, `#globex-tam-bridge`).

### 9.1 Historical Audit Checkpoints (`v1.0` vs. `v2.0` Quick Verification)
- **Is `99.9%` uptime current for Globex?** No—that was `globex-sla-v1` (`superseded 2026-08-01`). Current uptime SLA is **99.95%**.
- **Is P1 response time `2 hours`?** No—`2 hours` was `v1.0`. Active `globex-sla-v2` guarantees **1-hour P1** response via `#globex-tam-bridge`.
- **Are SLA credits `10%/20%`?** No—`v1.0` was replaced by **15%** (`99.50%–99.94%`) and **30%** (`< 99.50%`), claimed within **30 calendar days** (`globex-sla-credits-pdf`).
- **Why did `v1.0` stay in the repository?** Retained strictly for historical 2025 enterprise contract auditing and compliance traceability; never apply `v1.0` metrics to 2026 incidents such as `TKT-2004` or `TKT-2007`.

### 9.2 Side-by-Side Worked Comparison (99.85% Monthly Uptime Event)
In `TKT-2007`, Globex experienced `99.85%` uptime (~65 downtime minutes in a 30-day cycle):
- Under retired `v1.0` (`99.9%` SLA, `10%` tier for `99.0%–99.89%`), a `99.85%` month would have received only a `10%` credit claimed within `15` business days.
- Under active `globex-sla-v2` (`99.95%` SLA, `15%` tier for `99.50%–99.94%`), that exact `99.85%` month earns a **15% credit** and gives Globex **30 calendar days** after month-end to file its `glx-diag` packet.
- Similarly, if a severe multi-rack outage ever drops availability to `99.30%`, `v2.0` immediately triggers the top **30%** credit tier (`< 99.50%`), whereas retired `v1.0` only paid `10%` until uptime sank below `99.00%`.

### 9.3 Summary Transition Audit Checklist
When reviewing historical 2025 vs. 2026 Globex SLA tickets, confirm: (1) `globex-sla-v1` is marked `superseded` effective `2026-08-01`; (2) active `globex-sla-v2` enforces **99.95% uptime**, **1-hour P1**, **4-hour P2**, **12-business-hour P3**, **15%/30% credits**, and a **30-calendar-day** claim window via `#globex-tam-bridge`; (3) all InfiniBand diagnostic submissions use `glx-diag --since <UTC>` rather than manual `nvidia-smi` email attachments; and (4) regional failover obeys **15m RTO / 1m RPO** across both `us-west-2` and `eu-north-1` production clusters, guaranteeing rapid recovery for synchronous multi-node GPU training pipelines and Lustre checkpoint storage without interrupting critical cluster workloads.
