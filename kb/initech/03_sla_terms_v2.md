---
tenant: initech
doc_id: initech-sla-v2
title: Initech Financial Tech Service Level Agreement (v2.0)
doc_type: sla_terms
version: '2.0'
effective_date: '2026-05-15'
status: active
supersedes: initech-sla-v1
---

# Initech Financial Tech Service Level Agreement (v2.0)

## 1. Agreement Scope & Supersession of `v1.0`
This Service Level Agreement (`initech-sla-v2`) defines availability guarantees, incident response targets, escalation channels, and service credit rules for **Initech Financial Tech** (`initech`) ledger and clearing deployments on Northwind Cloud. Effective **2026-05-15**, `initech-sla-v2` permanently supersedes [`initech-sla-v1`](04_sla_terms_v1.md), aligning availability commitments to **99.5% Monthly Uptime** and **8-hour P1 Critical** response via `#initech-settlement-noc`.

## 2. Covered Services & Monthly Uptime Commitment (`99.5%`)
Northwind Cloud commits to a **99.5% Monthly Uptime Percentage** across Initech's production financial clearing stack:
1. **Double-Entry Ledger Posting API** (`/v2/ledger/postings`, `/v2/accounts/*`)
2. **NACHA ACH & Fedwire ISO-20022 Batch Settlement Gateways** (`settlement-gw.initech.northwind.cloud`)
3. **Signed Settlement Webhook Dispatcher** (`evt_...` delivery engine)

**Uptime Calculation Formula:**
`Monthly Uptime % = ((Total Minutes in Calendar Month - Verified Downtime Minutes) / Total Minutes in Calendar Month) * 100`

In a standard 30-day billing cycle (`43,200` minutes), `99.5%` permits up to **216.0 minutes (3.6 hours)** of monthly downtime (including scheduled Federal Reserve clearing maintenance synchronization windows). An interval is counted as Unavailable only when multi-AZ synthetic probes record > 5% HTTP 5xx / `ERR-503-POOL` failures on `/v2/ledger/postings`.

## 3. Severity Classification & Response Commitments
| Priority | Operational Criteria | First Response SLA | Status Update Interval | Escalation Channel |
| --- | --- | --- | --- | --- |
| **P1 Critical** | Complete ledger posting outage, stalled end-of-day batch settlement (`TKT-3006`), or widespread `INI-ACH-502` rail failure | **8 hours** | Every 2 hours | `#initech-settlement-noc` |
| **P2 High** | Intermittent `ERR-401-TOKEN` auth failures (`TKT-3004`), webhook delivery lag > 10 min, or single-batch `INI-LEDGER-409` conflict | **24 hours** | Every 6 hours | `#initech-settlement-noc` |
| **P3 Normal** | Sandbox CLI flags, `pending` wire status check (`TKT-3007`), or billing threshold questions | **48 business hours** | Daily | Support Portal |

First response measures elapsed UTC time from ticket creation (`created_at`) until an assigned Financial Infrastructure Engineer posts an initial diagnostic analysis in `#initech-settlement-noc` or the ticket thread.

## 4. Service Credit Schedule (`10%` Tier) & Claim Deadline
When verified Monthly Uptime Percentage drops below **99.5%**, Initech qualifies for a **10% invoice service credit** on the affected monthly subscription invoice (see [`initech-sla-credits-pdf`](11_sla_credit_schedule.pdf) for claim procedures):

| Verified Monthly Uptime % | Service Credit Percentage | Equivalent Downtime (30-Day Month) |
| --- | --- | --- |
| `>= 99.50%` | 0% (Target Met) | `<= 216.0 minutes (3.6 hours)` |
| `< 99.50%` | **10% invoice credit** | `> 216.0 minutes` |

### 4.1 Strict Claim Window (`15 Business Days`)
Initech's `billing_admin` must submit an SLA credit request within **15 business days** after the end of the affected billing month, attaching redacted `ini-diag --since <UTC>` output and exact UTC timestamps. Approved credits offset the next monthly invoice and are never issued as cash refunds.

## 5. Boundary of Responsibility & Financial Rail Exclusions
Because clearing operations depend on external banking networks and customer accounting schemas, Monthly Uptime calculations exclude:
1. **Federal Reserve / NACHA Window Closures:** Official Federal Reserve Bank holidays, Fedwire weekend windows, and customer batch submissions arriving after the **16:45 EST** same-day NACHA cutoff.
2. **Customer Unbalanced Ledger Batches (`INI-LEDGER-409`):** API `409`/`422` rejections triggered when client postings fail double-entry zero-sum debit/credit validation or reuse an `Idempotency-Key` with mismatched amounts.
3. **Expired Webhook Keys (`24-Hour Grace`):** `ERR-401-TOKEN` / `INI-WHK-403` errors caused by customer receivers failing to rotate secrets within Initech's strict **24-hour** dual-key grace window.
4. **Rate-Limit Throttling (`800 RPM`):** HTTP `429` (`ERR-429-THROTTLE`) responses when unthrottled scripts exceed `800 RPM`.
5. **Scheduled Maintenance:** Upgrades announced at least **72 hours** ahead in `#initech-settlement-noc` during off-rail weekend hours.

## 6. Post-Incident RCA, NOC Escalation & Disaster Recovery
- **Hour-4 Escalation Guard:** Any P1 ticket unacknowledged at Hour 4 auto-pages the Primary Settlement NOC Lead in `#initech-settlement-noc`.
- **5-Business-Day Regulatory RCA:** Every P1 outage affecting clearing batches receives a written RCA detailing ACID transaction integrity and reconciliation counts within 5 business days.
- **Disaster Recovery Targets:** Ledger database and settlement DLQ regional failover target **60-minute RTO** and **15-minute RPO** per [`initech-rb-dr-pdf`](12_runbook_failover_dr.pdf).

## 7. Worked SLA Credit & Severity Examples
- **Example 1 (`TKT-3006` — P1 Batch Settlement Stall):** All Initech accounts experience timeouts on end-of-day batch settlement APIs for 260 minutes in a 30-day month (`43,200` min). Uptime = `((43,200 - 260) / 43,200) * 100 = 99.398%`. Because `99.398% < 99.50%`, Initech earns a **10% credit** when claimed within **15 business days**, and receives P1 response within **8 hours** via `#initech-settlement-noc`.
- **Example 2 (`16:45 EST` Missed Cutoff):** A customer submits an ACH batch at `17:02 EST` and sees `INI-ACH-502` deferral to the next banking day. Deferred settlement due to missed NACHA cutoff is normal rail behavior, not SLA downtime.
- **Example 3 (`ERR-401-TOKEN` After Hour 26 — `TKT-3004`):** A CI runner throws `ERR-401-TOKEN` 26 hours after a webhook key rotation. Because Initech's dual-key grace window is strictly **24 hours**, this is a customer credential rotation issue (`P2 High`, 24-hour response) rather than an SLA outage.

## 8. Multi-Region Settlement Probe & Maintenance Governance
Northwind Cloud verifies Initech's production clearing stack continuously from `us-east-1` and `us-west-2` financial synthetic probes:
1. **ACID Ledger Probe:** Every 60 seconds, a canary double-entry zero-sum transaction executes against an isolated probe tenant and verifies serializable commit latency `< 150ms`.
2. **Webhook Dispatch Probe:** Validates `X-Initech-Signature` generation and `processed_events` deduplication throughput every 60 seconds.
3. **Bank Rail Heartbeat:** Monitors `stunnel` / mTLS socket readiness toward NACHA and Fedwire gateway endpoints during official US banking hours (`06:00–18:30 EST`).

### 8.1 Scheduled Weekend Clearing Maintenance
Planned database vacuuming, PostgreSQL minor upgrades, and HSM key rotations occur exclusively on Saturday nights (`23:00–03:00 EST`) outside Federal Reserve Fedwire operating windows and are announced **72 hours** in advance in `#initech-settlement-noc`. Approved **10%** SLA credits apply solely to subsequent monthly base-plan invoices (`Standard Monthly` or `Team Monthly`) and never apply to `Pro Overage Pack` charges.

## 9. Credit Reconciliation Timeline & Regulatory RCA Deliverables
1. **Claim Submission (`<= 15 Business Days`):** Initech's `billing_admin` attaches redacted `ini-diag --since <UTC>` traces, affected ledger workspace IDs, and Monthly Uptime calculations proving verified availability dropped below **99.5%** (`> 216.0` minutes downtime in a 30-day cycle).
2. **Billing SRE Verification (`<= 10 Business Days`):** Financial SREs reconcile submitted logs against internal synthetic ACID probe records and bank gateway metrics.
3. **Invoice Offset & Dispute Path:** Approved **10%** invoice credits post automatically to the next monthly invoice cycle. Disputed intervals escalate jointly inside `#initech-settlement-noc` within 5 business days alongside the 5-day Blameless Post-Mortem RCA.

### 9.1 Quick Reference of Active SLA Metrics (`initech-sla-v2`)
- **Monthly Uptime Guarantee:** `99.5%` (`216.0` minutes allowed downtime in a 30-day cycle)
- **P1 Critical Response:** `8 hours` (`2-hour` updates in `#initech-settlement-noc`; Hour-4 auto-escalation)
- **P2 High / P3 Normal Response:** `24 hours` P2 / `48 business hours` P3
- **Credit Tier & Cap:** Flat `10%` monthly base-plan invoice credit when verified availability drops `< 99.5%`
- **Claim Deadline & Tooling:** `15 business days` after month-end using `ini-diag --since <UTC>`
- **DR Consistency Targets:** `60-minute RTO` / `15-minute RPO` (`initech-rb-dr-pdf`), enforcing `ini-cli journal verify --all-open` before reopening live ACH/Fedwire batch transmissions. All approved service credits post strictly as offsets on future base-plan invoices within one billing cycle and never apply to `Pro Overage Pack` ($450) purchases or custom clearing-rail engineering fees.
