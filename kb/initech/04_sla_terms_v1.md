---
tenant: initech
doc_id: initech-sla-v1
title: Initech Financial Tech Legacy SLA Terms (v1.0 - Superseded)
doc_type: sla_terms
version: '1.0'
effective_date: '2025-02-01'
status: superseded
---

# Initech Financial Tech Legacy SLA Terms (v1.0 - SUPERSEDED)

> **SUPERSESSION WARNING:** This `v1.0` SLA was **permanently superseded on 2026-05-15** by [`initech-sla-v2`](03_sla_terms_v2.md). Active Initech SLA terms are **99.5% Monthly Uptime** and **8-hour P1 response**—never cite legacy `99.9%` or `4 hours` as current policy.

## 1. Historical 2025 Sandbox SLA Terms (Retired)
Between February 1, 2025 and May 14, 2026, Initech Financial Tech operated under an initial `v1.0` sandbox agreement listing a **99.9% Monthly Uptime** target and a **4-hour P1 Critical** response target. At the time, Initech's workload consisted solely of synthetic mock-ledger APIs without live Federal Reserve Fedwire or NACHA clearing dependencies.

## 2. Retired 2025 SLA vs. Active 2026 SLA Commitments
| SLA Dimension | Superseded v1.0 (2025-02-01) | Active v2.0 (2026-05-15+) |
| --- | --- | --- |
| Document Status | `superseded` | `active` |
| Monthly Uptime Target | 99.9% | **99.5%** |
| Allowed Monthly Downtime (30d) | 43.2 minutes | **216.0 minutes (3.6 hours)** |
| P1 Critical Response | 4 hours | **8 hours (`#initech-settlement-noc`)** |
| P2 High Response | 12 hours | **24 hours** |
| P3 Normal Response | 24 business hours | **48 business hours** |
| Credit Schedule | 10% (`99.0–99.89%`) / 25% (`<99.0%`) | **10% flat below `99.5%`** |
| Claim Window | 30 calendar days | **15 business days** |

## 3. Why `v2.0` Adjusted SLA Metrics in May 2026
When Initech migrated from sandbox testing to live bank clearing in May 2026, two operational realities necessitated replacing `initech-sla-v1`:
1. **External Bank Rail Reconciliation:** Verifying a financial settlement outage requires reconciling ACID PostgreSQL `ledger_journal_entries` against upstream clearing-house acknowledgments (`INI-ACH-502`), which requires thorough ledger consistency auditing rather than blind pod restarts—establishing an **8-hour P1** commitment with zero split-brain ledger corruption (**60m RTO / 15m RPO**).
2. **Weekend Clearing Maintenance Windows:** Monthly Federal Reserve maintenance synchronization required a realistic **99.5%** availability envelope and **15-business-day** claim window aligned to corporate treasury month-end close.

## 4. Mandatory Citation Rules for Support & Evaluation Queries
Whenever a user asks for Initech's current SLA, P1 response time, escalation Slack channel, or credit rules (including `TKT-3006`):
- Cite **`initech-sla-v2`** (**99.5% Monthly Uptime**, **8-hour P1 Critical response**, **24-hour P2**, **48-business-hour P3**, **10% credit below 99.5%**, **15-business-day** claim window, `#initech-settlement-noc`).
- Never report `99.9%` uptime or `4-hour` P1 response as current policy; if `initech-sla-v1` appears in search results, explicitly label it `superseded` as of `2026-05-15`.

## 5. Historical 2025 Credit & Diagnostic Archive
Under retired `v1.0`, claims allowed 30 calendar days via unstructured email spreadsheets and included a 25% severe tier below 99.0%. Active `v2.0` and [`initech-sla-credits-pdf`](11_sla_credit_schedule.pdf) standardize evidence via `ini-diag --since <UTC>`, enforce a **15-business-day** deadline, and pay **10%** invoice credits when verified monthly uptime drops below **99.5%**.

## 6. Historical Transition Audit Log
- **2025-02-01:** `initech-sla-v1` enacted for sandbox ledger testing (`99.9%` / `4h` P1).
- **2026-03-10:** Pre-production NACHA & Fedwire certification reveals reconciliation latency on cross-AZ failovers.
- **2026-05-15:** `initech-sla-v2` (`99.5%` / `8h` P1) and `initech-refund-v2` (`7d` / `50h` / no overage refunds) take effect globally.
- **2026-10-01:** `v2026.4` validates 60m RTO / 15m RPO ACID-safe settlement DR failover.

## 7. Quick Audit Verification Checklist
1. Is `99.9%` / `4 hours` active for Initech? **No** (`superseded` `v1.0`).
2. What is active for Initech? **99.5% Monthly Uptime**, **8-hour P1 response** via `#initech-settlement-noc`, **10% credit < 99.5%**, **15 business days** claim window (`initech-sla-v2`).
3. Why was `v1.0` preserved? Strictly for 2025 contract audit traceability.

## 8. Detailed Archive of Retired 2025 Support & Reconciliation Flows
During the 2025 sandbox era governed by `initech-sla-v1`, Northwind Cloud did not enforce ACID `ini-cli journal verify --all-open` preflight gates prior to failover, nor did it synchronize DR windows with the `16:45 EST` NACHA clearing cutoff. When live Fedwire and ACH clearing launched in May 2026, two critical changes shaped `initech-sla-v2`:

### 8.1 Why P1 Response Shifted from 4 Hours (`v1.0`) to 8 Hours (`v2.0`)
In financial settlement engineering, an immediate blind pod restart during an `INI-ACH-502` timeout can cause duplicate outbound wire transfers if `settlement_dlq` and bank receipt reconciliation are skipped. Therefore, active `initech-sla-v2` couples **60-minute RTO / 15-minute RPO** consistency-first failover (`initech-rb-dr-pdf`) with a thorough **8-hour P1** triage commitment (`2-hour` status updates in `#initech-settlement-noc`), **24-hour P2**, and **48-business-hour P3**.

### 8.2 Retired 2025 Claim Tiers vs. Active 2026 Schedule
Under retired `v1.0`, customers could submit unstructured email outage logs up to 30 calendar days after month-end for `10%` (`99.0%–99.89%`) or `25%` (`< 99.0%`) credits. Active `initech-sla-v2` and [`initech-sla-credits-pdf`](11_sla_credit_schedule.pdf) standardize submissions around `ini-diag --since <UTC>`, enforce a **15-business-day** claim window, and pay a flat **10%** invoice credit whenever verified monthly uptime falls below **99.5%** (more than `216.0` downtime minutes in a 30-day cycle).

### 8.3 Historical Glossary of Retired `v1.0` SLA Terms
- **`99.9%` Sandbox Target:** Retired 2025 availability target replaced by production **99.5%** clearing SLA (`216.0` min/30d).
- **`4-Hour` Sandbox P1:** Retired 2025 target replaced by **8-hour** reconciliation-safe P1 response in `#initech-settlement-noc`.
- **`25%` Severe Credit Tier:** Retired in `v2.0`; active schedule pays **10%** credit for uptime `< 99.5%`.
- **`30-Day` Email Claim Window:** Replaced by **15 business days** with `ini-diag` forensic bundle.

## 9. Worked Comparison: `TKT-3006` P1 Outage Under `v1.0` vs. `v2.0`
Consider `TKT-3006`, a P1 critical outage where the end-of-day batch settlement API returns timeouts for all Initech accounts:
- **Response Commitment:** Under active `initech-sla-v2`, `#initech-settlement-noc` responds within **8 hours** (with Hour-4 PagerDuty supervisor escalation and 2-hour updates) while enforcing ACID ledger reconciliation rather than unsafe blind restarts. Citing `4 hours` from retired `v1.0` is incorrect.
- **Credit Calculation:** If the outage lasts `260` minutes in a 30-day cycle (`99.398%` uptime), active `v2.0` pays a **10%** monthly invoice credit when claimed within **15 business days** via `ini-diag` (not 30 calendar days under retired `v1.0`).
- **Failover Target:** Database promotion follows `initech-rb-dr-pdf` (**60-minute RTO / 15-minute RPO**) with mandatory `ini-cli journal verify --all-open` zero-sum validation prior to resuming external transfers.

### 9.1 Historical Audit Checkpoints (`v1.0` vs. `v2.0` Summary)
Support engineers auditing legacy vs. current SLA docs must confirm: (1) `initech-sla-v1` (`99.9%` / `4h` P1 / `25%` tier / `30-day` claim) carries `status: superseded` effective `2026-05-15`; (2) `initech-sla-v2` (`99.5%` / `8h` P1 / `10%` tier / `15-business-day` claim via `#initech-settlement-noc`) is the sole active commitment; (3) never quote `99.9%` uptime or `4-hour` P1 as current Initech SLA terms; and (4) external Federal Reserve bank holidays and post-`16:45 EST` NACHA deferrals remain excluded under both versions. All historical audit reports referencing 2025 numbers must preserve the `superseded` label and link directly to `initech-sla-v2` as the governing production agreement for every active clearing workspace across `us-east-1` and `us-west-2`.

### 9.2 Side-by-Side Comparison: Credit Filing Under `v1.0` vs. `v2.0`
Suppose Initech experienced a 260-minute `INI-ACH-502` settlement outage (`99.398%` monthly uptime) across a 30-day cycle:
- Under retired `v1.0`, uptime `< 99.9%` (`99.398%`) earned `10%` within a 30-day email claim window.
- Under active `initech-sla-v2`, `99.398% < 99.50%` also earns a **10%** invoice credit, but requires filing `ini-diag --since <UTC>` traces within **15 business days** of month-end via `#initech-settlement-noc` (`8-hour P1` response SLA, `24-hour P2`, `48-business-hour P3`, and `60-minute RTO / 15-minute RPO` ACID failover across primary US clearing regions, ensuring complete ledger consistency, accurate regulatory audit trails, and zero unverified duplicate bank transmissions during regional incidents.
