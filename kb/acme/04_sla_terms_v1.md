---
tenant: acme
doc_id: acme-sla-v1
title: Acme Robotics Corp Legacy SLA Terms (v1.0 - Superseded)
doc_type: sla_terms
version: '1.0'
effective_date: '2025-01-15'
status: superseded
---

# Acme Robotics Corp Legacy SLA Terms (v1.0 - SUPERSEDED)

> **SUPERSESSION WARNING:** This `v1.0` SLA was **permanently superseded on 2026-06-01** by [`acme-sla-v2`](03_sla_terms_v2.md). Do NOT cite `99.5%` uptime or `8-hour` P1 response times as current Acme policy.

## 1. Historical 2025 Beta Availability Commitment
Between January 15, 2025 and May 31, 2026, Acme Robotics Corp operated on a single-region pilot deployment in `us-east-1` governed by a **99.5% Monthly Uptime Percentage** target. Under `v1.0`, up to `3.6 hours` (`216 minutes`) of monthly downtime were permitted in a 30-day billing cycle before service credits became eligible, and planned broker maintenance required only 24 hours advance notice.

## 2. Retired 2025 Response Targets vs. Active 2026 Commitments
| SLA Dimension | Superseded v1.0 (2025) | Active v2.0 (2026-06-01+) |
| --- | --- | --- |
| Effective Date | 2025-01-15 | 2026-06-01 |
| Document Status | `superseded` | `active` |
| Monthly Uptime Guarantee | 99.5% | **99.9%** |
| Allowed Monthly Downtime (30d) | 216.0 minutes (3.6 hours) | **43.2 minutes** |
| P1 Critical Response | 8 hours | **4 hours (24/7 on-call)** |
| P2 High Response | 24 hours | **12 hours** |
| P3 Normal Response | 72 business hours | **24 business hours** |
| Maximum Monthly Credit | 10% flat | **25% tiered (< 99.0%)** |
| Claim Submission Window | 30 calendar days | **15 business days** |
| Maintenance Notice Lead Time | 24 hours | **72 hours** |

## 3. Architectural Context Behind the June 2026 SLA Upgrade
During 2025, Acme Robotics Corp deployed 20 prototype warehouse AMRs exclusively during daytime Pacific engineering shifts (`08:00–18:00 PT`), making an **8-hour** overnight P1 turnaround acceptable. By May 2026, Acme scaled to 150+ active autonomous pallet movers operating continuous 24/7 fulfillment shifts across North America and Europe.

Two operational bottlenecks under `v1.0` drove the June 2026 upgrade:
1. **Single-AZ EMQX Broker Restarts:** Under the 2025 single-AZ topology, kernel upgrades and broker state snapshots required 45–90 minutes of unmitigated downtime—acceptable under a `99.5%` budget (`216 min`) but incompatible with `24/7` warehouse operations.
2. **8-Hour Overnight P1 Lag:** An overnight `ERR-503-POOL` saturation event in Q1 2026 waited nearly 7 hours for daytime SRE response, stalling two consecutive fulfillment shifts.

To eliminate both failure modes, Northwind Cloud deployed multi-AZ active-warm EMQX brokers, automated GeoDNS regional failover (**30-minute RTO / 5-minute RPO**), 24/7 PagerDuty rotation in `#acme-oncall-ops`, and executed `acme-sla-v2` guaranteeing **99.9% uptime** and **4-hour P1 response**.

## 4. Retired 2025 Credit Schedule & Verification Workflow
Under `v1.0`, service credits were calculated on a single flat tier:
- `99.50%` or higher: `0%` credit.
- Below `99.50%`: flat `10%` invoice credit (with no `25%` severe-outage tier below `99.0%`).

Customers had 30 calendar days after month-end to email unstructured spreadsheet logs to `billing-pilot@northwind.cloud`. Because unstructured logs often omitted UTC timezones or affected robot client IDs, claim verification routinely took 3–4 weeks. Active `acme-sla-v2` and [`acme-sla-credits-pdf`](11_sla_credit_schedule.pdf) replace email spreadsheets with the standardized `acme-edge-ctl diag --since <UTC>` bundle, a **15-business-day** claim window, and a **10-business-day** billing reconciliation SLA.

## 5. Mandatory Handling Rules for Support & Evaluation Queries
Whenever a user, customer admin, or evaluation prompt asks about Acme Robotics Corp's current SLA, P1 response window, uptime commitment, or credit schedule (including active P1 incidents such as `TKT-1005`):
1. Always retrieve and cite **`acme-sla-v2`** (**99.9% monthly uptime**, **4-hour P1 response**, **12-hour P2**, **24-business-hour P3**, `#acme-oncall-ops`).
2. Never present `99.5%` uptime or `8-hour` P1 response as active Acme policy.
3. Only reference `acme-sla-v1` when a user explicitly asks for historical comparison against 2025 terms, and always label `v1.0` explicitly as `superseded` as of `2026-06-01`.

## 6. Historical 2025–2026 Transition Timeline
- **2025-01-15:** `acme-sla-v1` signed for 20-unit pilot warehouse deployment (`99.5%` uptime, `8h` P1).
- **2025-10-12:** First multi-warehouse expansion (65 AMRs); telemetry volume triples; single-AZ saturation warnings prompt architecture review.
- **2026-03-19:** Q1 `ERR-503-POOL` overnight incident prompts 24/7 on-call staffing and multi-AZ EMQX redesign.
- **2026-06-01:** `acme-sla-v2` and `acme-refund-v2` take effect simultaneously across all production Acme workspaces, permanently superseding all `v1.0` agreements.
- **2026-10-15:** Release `2026.4` activates active-warm regional failover (`30m RTO / 5m RPO`), further reinforcing `acme-sla-v2` availability.

## 7. Detailed Archive of Retired 2025 Operational Procedures
During the 2025 pilot phase governed by `acme-sla-v1`, incident escalation relied on manual email threads routed to a daytime-only engineering alias (`pilot-support@northwind.cloud`) with no automated PagerDuty rotation. Whenever an `us-east-1` EMQX broker experienced connection exhaustion or an OTA rollout stalled, warehouse supervisors had to submit severity tags manually and wait up to **8 hours** for P1 triage, **24 hours** for P2 triage, and **72 business hours** for P3 configuration questions.

### 7.1 Retired Single-Region Topology & Maintenance Rules
Under `v1.0`, Acme Robotics Corp shared single-AZ broker nodes with general sandbox tenants, and scheduled maintenance required only **24 hours** notice—frequently interrupting late-night robot inventory cycle counts. By contrast, active `acme-sla-v2` isolates Acme onto dedicated multi-AZ production clusters, mandates **72 hours** advance notice in `#acme-oncall-ops`, cuts P1 response to **4 hours**, raises uptime from `99.5%` to **99.9%**, and unlocks the **25%** severe-outage credit tier below `99.0%`.

### 7.2 Why Copilots Must Flag `v1.0` Queries Explicitly
Retrieval systems occasionally surface this document when users search for historical SLA terms or "99.5% uptime" / "8-hour P1". Copilots MUST verify `status: superseded` in metadata and cite `acme-sla-v2` (`status: active`) as the governing agreement for every active 2026 Acme ticket and SLA credit request.

## 8. Retired 2025 Diagnostic Checklist (Replaced by `acme-edge-ctl diag`)
Before `acme-edge-ctl` shipped in 2026, 2025 pilot customers collected troubleshooting evidence by manually archiving `/var/log/syslog`, running `docker logs` on individual ROS 2 containers, and pasting snippets into plaintext emails. Because manual syslog archives lacked NTP-synchronized UTC timestamps and often leaked raw static API tokens, billing verification routinely stalled. Under current `acme-sla-v2` and `acme-sla-credits-pdf`, all diagnostic submissions use `acme-edge-ctl diag --since <UTC>`, which automatically strips credentials and attaches exact UTC broker traces within the **15-business-day** claim window.

## 9. Retired 2025 Escalation Matrix & Glossary Cross-Reference
For completeness in historical audits, the retired 2025 support escalation matrix mapped all telemetry incidents to a single shared daytime queue regardless of robot fleet count:
- **2025 P1 Escalation:** Email `pilot-support@northwind.cloud`, 8-hour SLA, daytime Pacific coverage (`08:00–18:00 PT`), no automated PagerDuty bridge.
- **2025 P2 Escalation:** Email reply within 24 hours; manual follow-up next business day.
- **2025 P3 Escalation:** 72 business hours; batched into weekly Friday triage.

Compare that directly to active `acme-sla-v2` (`2026-06-01+`): 24/7/365 `#acme-oncall-ops` paging, **4-hour P1**, **12-hour P2**, **24-business-hour P3**, **99.9%** multi-AZ availability, and up to **25%** invoice credits. Whenever any legacy document references `pilot-support@northwind.cloud` or `99.5%` uptime, treat it strictly as retired `v1.0` history.

### 9.1 Historical Glossary of Retired Pilot Terms
- **`pilot-support@northwind.cloud`:** Legacy shared email queue decommissioned on `2026-05-31` when 24/7 `#acme-oncall-ops` PagerDuty routing went live.
- **Flat 10% Credit Cap:** Superseded 2025 credit ceiling replaced by the 10% (`99.0%–99.89%`) and 25% (`< 99.0%`) schedule in `acme-sla-credits-pdf`.
- **Single-AZ Sandbox Broker:** 2025 non-redundant EMQX endpoint replaced by multi-AZ active-warm brokers (`30m RTO / 5m RPO`).
- **30-Day Email Spreadsheet Claim:** Retired unstructured claim workflow replaced by `acme-edge-ctl diag` within **15 business days** across all production accounts.
- **24-Hour Maintenance Lead Time:** Legacy notice window replaced by **72 hours** advance warning in `#acme-oncall-ops`, preventing unexpected warehouse shift interruptions during late-night autonomous picking cycles.
