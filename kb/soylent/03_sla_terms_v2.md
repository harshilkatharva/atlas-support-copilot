---
tenant: soylent
doc_id: soylent-sla-v2
title: Soylent Data Labs Service Level Agreement (v2.0)
doc_type: sla_terms
version: '2.0'
effective_date: '2026-09-01'
status: active
supersedes: soylent-sla-v1
---

# Soylent Data Labs Service Level Agreement (v2.0)

## 1. Agreement Scope & Supersession
This Service Level Agreement (`soylent-sla-v2`) defines availability guarantees, incident severity commitments, escalation bridges, and service credit remedies for **Soylent Data Labs** (`soylent`) genomics pipelines and sample registries on Northwind Cloud. Effective **2026-09-01**, `soylent-sla-v2` permanently supersedes [`soylent-sla-v1`](04_sla_terms_v1.md), elevating Monthly Uptime commitments from `99.8%` to **`99.9%`** and cutting P1 critical incident response from `4 hours` to **`2 hours`**.

## 2. Covered Services & Monthly Uptime Percentage (`99.9%`)
Northwind Cloud commits to a **99.9% Monthly Uptime Percentage** across Soylent's production bio-data stack:
1. **Nextflow Pipeline Orchestrator & Job Dispatcher** (`nf-api.soylent.northwind.cloud`)
2. **Sample Registry PostgreSQL Cluster & Metadata REST API** (`/v2/samples/*`, `/v2/manifests/*`)
3. **FASTQ Checksum & Active Storage Gateway** (Standard-tier object ingestion)

**Uptime Formula:**
`Monthly Uptime % = ((Total Minutes in Calendar Month - Verified Downtime Minutes) / Total Minutes in Calendar Month) * 100`

In a 30-day cycle (`43,200` minutes), `99.9%` permits at most **43.2 minutes** of unscheduled unavailability. An interval is counted as Unavailable when multi-AZ synthetic probes record > 5% HTTP `5xx` / `ERR-503-POOL` errors across `/v2/samples/*` or Nextflow orchestration endpoints, or when PostgreSQL sample-registry replica lag causes widespread read-endpoint `ERR-503-POOL` failures (`TKT-4006`).

## 3. Severity Matrix & Response Commitments
| Priority | Operational Criteria | First Response SLA | Update Cadence | Escalation Channel |
| --- | --- | --- | --- | --- |
| **P1 Critical** | Pipeline API outage, sample-registry replica lag > 30m causing `ERR-503-POOL` (`TKT-4006`), or multi-AZ orchestrator stall | **2 hours** (24/7 SRE) | Every 45 minutes | `#soylent-pipeline-sre` |
| **P2 High** | Single-zone `SOY-FUSION-504` mount regression, delayed webhook `ERR-401-TOKEN`, or `SOY-MD5-422` verifier backlog | **8 hours** | Every 3 hours | `#soylent-pipeline-sre` |
| **P3 Normal** | Glacier restore timing question (`SOY-GLACIER-403`), quota inquiry, or billing fee clarification | **24 business hours** | Daily | Support Portal |

Response SLA measures elapsed UTC wall-clock time from ticket creation until an assigned Bio-Infrastructure SRE posts initial diagnostic findings in `#soylent-pipeline-sre` or the ticket thread.

## 4. Service Credit Schedule (`10%` & `25%`) & 10-Business-Day Claim Window
When verified Monthly Uptime drops below **99.9%**, Soylent earns invoice service credits per [`soylent-sla-credits-pdf`](11_sla_credit_schedule.pdf):

| Verified Monthly Uptime % | Service Credit Percentage | Equivalent Monthly Downtime (30-Day Cycle) |
| --- | --- | --- |
| `>= 99.90%` | 0% (Target Met) | `<= 43.2 minutes` |
| `99.00%` to `99.89%` | **10% invoice credit** | `43.3 minutes` to `7.2 hours` |
| `< 99.00%` | **25% invoice credit** | `> 7.2 hours` |

### 4.1 Strict Claim Window (`10 Business Days`)
Soylent's `billing_admin` must file an SLA credit claim ticket within **10 business days** after the close of the affected calendar month, attaching redacted `soy-diag --since <UTC>` output. Approved credits offset the next monthly subscription invoice and are never issued as cash refunds.

## 5. Boundary of Responsibility & Bio-Data Exclusions
Monthly Uptime excludes failures caused by customer pipeline configuration or cold-storage lifecycle choices:
1. **Glacier / Deep Archive Cold Storage (`SOY-GLACIER-403`):** HTTP `403 InvalidObjectState` errors when Nextflow workflows attempt direct streaming on `.fastq.gz` objects moved to archival tiers without running upstream `soylent-cli storage rehydrate`. Note that Bulk (`5–12h`), Standard (`3–5h`), and Expedited (`1–5m`) restoration lead times are inherent object-store mechanics, not downtime.
2. **POSIX Fusion Streaming on Cold Data (`SOY-FUSION-504`):** `ENOTSUP` or `gzip: unexpected end of file` crashes when customers enable Fusion lazy mounting on unhydrated objects instead of staging to local `/scratch`.
3. **Corrupt Sequencer Uploads / `-resume` Cache (`SOY-MD5-422`):** Multipart ETag mismatches or cached truncated downloads in customer `-work-dir` folders.
4. **Rate-Limit Throttling (`1,800 RPM`) & Expired Webhooks (`96h` Grace):** Client bursts exceeding `1,800 RPM` (`ERR-429-THROTTLE`) or keys older than `96 hours` (`ERR-401-TOKEN`).
5. **Scheduled Maintenance:** Upgrades announced >= **72 hours** prior in `#soylent-pipeline-sre`.

## 6. Escalation, Post-Mortem RCA & Disaster Recovery
- **60-Minute P1 Escalation Guard:** Any P1 ticket unacknowledged at Minute 60 auto-pages the Lead Genomics Infrastructure SRE in `#soylent-pipeline-sre`.
- **5-Business-Day RCA:** Every P1 outage receives a written RCA detailing sample-registry replication metrics and pipeline recovery actions.
- **Disaster Recovery:** Control-plane and sample registry failover targets **20-minute RTO** and **5-minute RPO** per [`soylent-rb-dr-pdf`](12_runbook_failover_dr.pdf).

## 7. Worked SLA Credit Example (`TKT-4006` Replica Lag Event)
Suppose primary PostgreSQL sample-registry replica lag exceeds 30 minutes (`TKT-4006`), triggering 68 minutes of verified `ERR-503-POOL` unavailability across read endpoints in a 30-day cycle (`43,200` minutes):
- `Monthly Uptime % = ((43,200 - 68) / 43,200) * 100 = 99.843%`.
- `99.843%` falls inside **`99.00%–99.89%`**, earning Soylent a **10% invoice credit** provided the `soy-diag` claim ticket is submitted within **10 business days** of month-end.

## 8. Synthetic Probe Methodology, Maintenance & Reconciliation Governance
Northwind Cloud validates Soylent Data Labs' production bio-data control plane continuously across `us-east-1` and `eu-central-1` using three automated probes:
1. **Sample Registry Probe (`/v2/samples/health`):** Executes a read/write synthetic query every 60 seconds and verifies replica lag `< 60 seconds`, flagging any `ERR-503-POOL` responses immediately.
2. **Nextflow Dispatch Probe (`nf-api.soylent.northwind.cloud`):** Verifies DAG job submission and webhook queue readiness every 60 seconds.
3. **Standard-Tier FASTQ Checksum Probe:** Verifies `checksum.sha256` manifest validation APIs without touching customer `GLACIER` / `DEEP_ARCHIVE` buckets.

### 8.1 Scheduled Maintenance & Billing Credit Rules
- **72-Hour Notice:** Planned PostgreSQL sample-registry vacuuming, PgBouncer upgrades, and Nextflow runner AMI refreshes are announced at least **72 hours** in advance in `#soylent-pipeline-sre` during low-utilization weekend windows.
- **10-Business-Day Reconciliation SLA:** Once `billing_admin` submits a valid `soy-diag --since <UTC>` claim packet within **10 business days** of month-end, Bio-Infrastructure SREs reconcile metrics within 10 business days and apply approved `10%` or `25%` credits to the next monthly invoice.
- **Maximum Monthly Credit Cap:** Total SLA credits for any billing month cannot exceed **25%** of the affected monthly subscription fee and never apply as cash refunds or cover Expedited Glacier pass-through charges.

## 9. Escalation Contacts, Multi-Region Endpoints & SLA Audit Trail
### 9.1 24/7 Escalation Roster (`#soylent-pipeline-sre`)
- **Primary P1 Bridge (`2-hour SLA`):** `#soylent-pipeline-sre` (24/7 Bio-Infrastructure SRE rotation, 45-minute status updates).
- **Automatic Minute-60 Escalation:** Unacknowledged P1 tickets page the Lead Genomics Infrastructure SRE and Database Reliability Lead simultaneously.
- **Secondary P2 / P3 Targets:** `8 hours` for P2 High (`SOY-FUSION-504` regressions, `ERR-401-TOKEN` bursts) and `24 business hours` for P3 Normal (`SOY-GLACIER-403` timing or billing questions).

### 9.2 Regional Service Endpoints Covered by `soylent-sla-v2`
| Region | Orchestrator Endpoint | Sample Registry Endpoint | DR Failover Target |
| --- | --- | --- | --- |
| `us-east-1` | `nf-api.us.soylent.northwind.cloud` | `/v2/samples/*` (Primary AZ-a/b) | `20m RTO / 5m RPO` (`us-west-2` standby) |
| `eu-central-1` | `nf-api.eu.soylent.northwind.cloud` | `/v2/samples/*` (Primary AZ-a/b) | `20m RTO / 5m RPO` (`eu-west-1` standby) |

### 9.3 Joint Outage Review Protocol
If Soylent contests a downtime exclusion (for example, distinguishing a Northwind Cloud `ERR-503-POOL` sample-registry stall from a customer `SOY-GLACIER-403` cold-bucket error), `#soylent-pipeline-sre` conducts a joint telemetry audit comparing `soy-diag` logs against internal PgBouncer and synthetic probe records within 5 business days. All approved service credits (`10%` for `99.00%–99.89%`, `25%` for `< 99.00%`) post automatically to the subsequent monthly invoice cycle and apply strictly to base `Lab Starter`, `Lab Pro`, or `Lab Scale` subscription charges, excluding Expedited Glacier restores and third-party sequencing transfer links. Never submit unstructured spreadsheet claims after the **10-business-day** deadline; always package redacted `soy-diag` logs cleanly.
