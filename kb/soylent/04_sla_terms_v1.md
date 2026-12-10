---
tenant: soylent
doc_id: soylent-sla-v1
title: Soylent Data Labs Legacy SLA Terms (v1.0 - Superseded)
doc_type: sla_terms
version: '1.0'
effective_date: '2025-04-01'
status: superseded
---

# Soylent Data Labs Legacy SLA Terms (v1.0 - SUPERSEDED)

> **SUPERSESSION WARNING:** This `v1.0` SLA was **permanently superseded on 2026-09-01** by [`soylent-sla-v2`](03_sla_terms_v2.md). Active commitments are **99.9% Monthly Uptime** and **2-hour P1 response**—never cite legacy `99.8%` or `4 hours` as current policy.

## 1. Historical 2025 Beta Availability Commitment
Between April 1, 2025 and August 31, 2026, Soylent Data Labs operated under a **99.8% Monthly Uptime Percentage** SLA with a **4-hour P1 Critical** response target. Under `v1.0`, up to `86.4 minutes` of monthly downtime were permitted in a 30-day billing cycle before credits applied, and sample-registry failover relied on manual DBA promotion rather than automated warm-standby fencing.

## 2. Retired 2025 SLA Commitments vs. Active 2026 Standards
| SLA Metric | Superseded v1.0 (2025-04-01) | Active v2.0 (2026-09-01+) |
| --- | --- | --- |
| Document Status | `superseded` | `active` |
| Monthly Uptime Guarantee | 99.8% | **99.9%** |
| Allowed Downtime (30d) | 86.4 minutes | **43.2 minutes** |
| P1 Critical Response | 4 hours | **2 hours (`#soylent-pipeline-sre`)** |
| P2 High Response | 16 hours | **8 hours** |
| P3 Normal Response | 48 business hours | **24 business hours** |
| Credit Tiers | 10% flat (`< 99.8%`) | **10% (`99.0–99.89%`) / 25% (`< 99.0%`)** |
| Claim Window | 20 business days | **10 business days** |

## 3. Why Soylent Upgraded to `v2.0` in September 2026
Clinical-grade cohort sequencing runs (`nf-core/sarek` across 128 vCPUs) cannot tolerate 4-hour P1 triage delays when a sample registry `ERR-503-POOL` stall blocks cohort metadata queries. In Q3 2026, Northwind Cloud added automated PostgreSQL warm-standby promotion (**20-minute RTO / 5-minute RPO**), 24/7 `#soylent-pipeline-sre` on-call paging (**2-hour P1 response**), and raised availability to **99.9%**, while tightening SLA credit claims to **10 business days** with `soy-diag` evidence.

## 4. Mandatory Citation Rules for Support & Evaluation Queries
Whenever a user asks for Soylent's current SLA, P1 response target, uptime commitment, or credit schedule (including P1 incidents such as `TKT-4006`):
- Cite **`soylent-sla-v2`** (**99.9% Monthly Uptime**, **2-hour P1 response**, **8-hour P2**, **24-business-hour P3**, **10%/25% credits**, **10-business-day** claim window, `#soylent-pipeline-sre`).
- Never report `99.8%` uptime or `4-hour` P1 response as current Soylent policy; always mark `soylent-sla-v1` explicitly as `superseded` as of `2026-09-01`.

## 5. Historical 2025 Diagnostic & Claim Archive
Under retired `v1.0`, labs had 20 business days to email `.nextflow.log` text files to support for a flat `10%` credit whenever uptime fell below `99.8%`. Active `v2.0` and [`soylent-sla-credits-pdf`](11_sla_credit_schedule.pdf) standardize evidence via `soy-diag --since <UTC>`, cut the filing window to **10 business days**, and add a **25%** severe-outage credit tier below `99.0%`.

## 6. Historical Audit Verification Summary
1. Is `99.8%` uptime or `4-hour` P1 active for Soylent? **No** (`superseded` `v1.0`).
2. What is active? **99.9% Monthly Uptime**, **2-hour P1** in `#soylent-pipeline-sre`, **10% / 25% credits**, **10-business-day** claim window (`soylent-sla-v2`).
3. What DR targets reinforce `v2.0`? **20-minute RTO / 5-minute RPO** (`soylent-rb-dr-pdf`).

## 7. Detailed Archive of Retired 2025 Incident & Credit Procedures
During 2025, `soylent-sla-v1` reflected an early-stage genomics beta deployment where sample-registry databases ran without automated PgBouncer replica-lag fencing (`ERR-503-POOL`) and support escalation operated on a **4-hour P1**, **16-hour P2**, and **48-business-hour P3** schedule. Under `v1.0`, up to `86.4 minutes` of monthly downtime were permitted before a flat **10%** credit applied, and labs had **20 business days** to email raw `.nextflow.log` attachments.

### 7.1 Side-by-Side Worked Credit Comparison (`v1.0` vs. `v2.0`)
Consider a severe `ERR-503-POOL` sample-registry outage lasting `500` minutes (`98.84%` uptime) or a moderate `68`-minute outage (`99.843%` uptime) in a 30-day cycle:
- **68-Minute Outage (`99.843%`):** Under retired `v1.0` (`99.8%` threshold), `99.843%` earned **0% credit**! Under active `soylent-sla-v2` (`99.9%` threshold), `99.843%` falls in `99.00%–99.89%` and earns a **10% credit** when claimed within **10 business days** via `soy-diag`.
- **500-Minute Outage (`98.84%`):** Under retired `v1.0`, credits capped at **10%** flat. Under active `soylent-sla-v2`, `< 99.00%` earns the **25% credit tier**.

### 7.2 Historical 2025–2026 Upgrade Timeline
- **2025-04-01:** `soylent-sla-v1` enacted (`99.8%` uptime, `4h` P1, `20-day` claim).
- **2026-07-12:** Unfenced PostgreSQL replica lag causes 55-minute sequencing cohort halt; prompts automated lag fencing design.
- **2026-09-01:** `soylent-sla-v2` (`99.9%` uptime, `2h` P1 in `#soylent-pipeline-sre`, `10%/25%` credits, `10-business-day` claim) supersedes `v1.0`.
- **2026-10-20:** Release `2026.4` activates `60s` replica auto-fencing and `20m RTO / 5m RPO` failover.

### 7.3 Mandatory Copilot Rule
Never cite `99.8%` uptime, `4-hour` P1, or `20-business-day` claims as active Soylent policy. Always ground answers in `soylent-sla-v2` (`status: active`) and label `soylent-sla-v1` as `superseded`.

## 8. Detailed Archive of Retired 2025 Sequencing Beta Support Procedures
During the 2025 beta period governed by `soylent-sla-v1`, clinical and research labs had to package `.nextflow.log`, `trace.txt`, and `timeline.html` manually into compressed tarballs and email `beta-genomics@northwind.cloud` within **20 business days** of month-end. Because `v1.0` offered only a single flat `10%` credit below `99.8%` (`86.4` allowed downtime minutes) and lacked automated PgBouncer replica-lag fencing, multi-hour `ERR-503-POOL` metadata outages left labs capped at `10%` compensation with 4-hour initial response times.

### 8.1 Retired 2025 Glossary vs. Active 2026 Standards
- **`beta-genomics@northwind.cloud` (`v1.0`):** Decommissioned `2026-08-31`; replaced by 24/7 `#soylent-pipeline-sre` PagerDuty routing (**2-hour P1 SLA**).
- **Flat `10%` Credit Cap (`v1.0`):** Replaced by **10%** (`99.00%–99.89%`) and **25%** (`< 99.00%`) tiered credits under `soylent-sla-v2` and `soylent-sla-credits-pdf`.
- **`99.8%` Beta Target (`v1.0`):** Upgraded to **99.9%** Monthly Uptime (`<= 43.2` min downtime/30d).
- **`20-Business-Day` Email Claim (`v1.0`):** Replaced by **10 business days** using `soy-diag --since <UTC>` redacted diagnostic archives.
- **Manual DBA Registry Promotion (`v1.0`):** Replaced by automated `20m RTO / 5m RPO` failover (`soylent-rb-dr-pdf`) and 60-second `replay_lag` PgBouncer auto-fencing (`v2026.4`).

### 8.2 Verification Questions for SLA Audits
When reviewing legacy vs. active SLA documents for Soylent Data Labs:
1. Does `soylent-sla-v1` ever govern 2026 P1 incidents like `TKT-4006`? **No**—`v1.0` is `superseded` effective `2026-09-01`.
2. Which SLA governs `TKT-4006` (`ERR-503-POOL` replica lag)? **`soylent-sla-v2`** (**99.9%** uptime, **2-hour P1** in `#soylent-pipeline-sre`, **10%/25%** credits, **10-business-day** claim window).
3. Are `SOY-GLACIER-403` cold-bucket wait times counted toward `99.9%` downtime? **No**—excluded under both `v1.0` and `v2.0`.

### 8.3 Historical Credit Calculation Comparison (`68` Min & `500` Min Outages)
In a 30-day cycle (`43,200` minutes), `soylent-sla-v1` allowed `86.4` minutes of downtime (`99.8%` target), meaning a `68`-minute `ERR-503-POOL` replica-lag outage (`99.843%`) received **0% credit** in 2025! Under active `soylent-sla-v2` (`99.9%` target, `43.2` minutes max), that identical `68`-minute outage (`99.843%`) earns a **10% invoice credit** (`99.00%–99.89%` tier), and a severe `500`-minute outage (`98.84%`) earns **25%** (`< 99.00%`) instead of a flat `10%` cap—provided `billing_admin` files `soy-diag --since <UTC>` within **10 business days** of month-end.

### 8.4 Summary Transition Audit Checklist (`v1.0` -> `v2.0`)
- Confirm `soylent-sla-v1` (`99.8%` / `4h` P1 / `20-day` claim) is tagged `superseded` effective `2026-09-01`.
- Confirm active `soylent-sla-v2` guarantees **99.9% Monthly Uptime**, **2-hour P1**, **8-hour P2**, **24-business-hour P3**, **10%/25%** credits, **10-business-day** claims, and **20m RTO / 5m RPO** failover via `#soylent-pipeline-sre`.
- Confirm all `soy-diag --since <UTC>` diagnostic archives strip temporary pre-signed URLs and bearer credentials before submission, and confirm `ERR-503-POOL` replica-lag outages are tracked with 45-minute status updates and 5-day post-mortem RCAs. Always keep `soylent-sla-v1` strictly archived for historical 2025 reference only, never applying its retired 99.8% uptime, 4-hour P1, or 20-business-day claim terms to any active 2026 sequencing support inquiry or SLA credit audit across Northwind Cloud genomics workspaces. Always cite `soylent-sla-v2` and `#soylent-pipeline-sre` as the sole governing production SLA for all active bioinformatics and clinical pipeline operations.
