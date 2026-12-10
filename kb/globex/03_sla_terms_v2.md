---
tenant: globex
doc_id: globex-sla-v2
title: Globex Enterprise Systems Service Level Agreement (v2.0)
doc_type: sla_terms
version: '2.0'
effective_date: '2026-08-01'
status: active
supersedes: globex-sla-v1
---

# Globex Enterprise Systems Service Level Agreement (v2.0)

## 1. Agreement Scope & Supersession
This Service Level Agreement (`globex-sla-v2`) defines availability guarantees, incident severity targets, dedicated TAM escalation bridges, and service credit schedules for **Globex Enterprise Systems** (`globex`) distributed AI training infrastructure on Northwind Cloud. Effective **2026-08-01**, `globex-sla-v2` permanently supersedes [`globex-sla-v1`](04_sla_terms_v1.md), elevating Monthly Uptime commitments from `99.9%` to **`99.95%`** and cutting P1 Critical response time from `2 hours` to **`1 hour`**.

## 2. Monthly Uptime Percentage Commitment (`99.95%`)
Northwind Cloud guarantees a **99.95% Monthly Uptime Percentage** across Globex's production AI compute stack:
1. **Kubernetes GPU Control Plane & Scheduler API** (`k8s-api.globex.northwind.cloud`)
2. **InfiniBand / RoCE v2 RDMA Inter-Node Fabric** (`mlx5_0` / `mlx5_1` leaf-spine switches)
3. **Lustre Parallel Checkpoint Filesystem & Object Sync Gateway** (`/mnt/lustre-ckpt`)

**Uptime Formula:**
`Monthly Uptime % = ((Total Minutes in Month - Verified Downtime Minutes) / Total Minutes in Month) * 100`

Under a 30-day month (`43,200` minutes), `99.95%` permits at most **21.6 minutes** of unscheduled unavailability before service credits apply. An interval counts as Unavailable when multi-node `nccl-tests` (`all_reduce_perf`) or Kubernetes scheduler API probes fail across two or more racks due to Northwind Cloud fabric, driver, or control-plane faults.

## 3. Severity Matrix & Dedicated TAM Response Commitments
| Priority | Criteria & Cluster Blast Radius | First Response Target | Update Cadence | Escalation Channel |
| --- | --- | --- | --- | --- |
| **P1 Critical** | Multi-node cluster outage, InfiniBand subnet drop, `ERR-429-THROTTLE` control-plane lockout (`TKT-2004`), or Lustre mount stall across >= 10% GPUs | **1 hour** (24/7 TAM + Fabric SRE) | Every 30 minutes | `#globex-tam-bridge` |
| **P2 High** | Single-node `GLX-OFED-209` driver regression, checkpoint sync lag > 15 min, or webhook `ERR-401-TOKEN` burst | **4 hours** | Every 2 hours | `#globex-tam-bridge` |
| **P3 Normal** | Single-pod `/dev/shm` sizing advice (`GLX-SHM-137`), quota inquiry, or billing credit question | **12 business hours** | Daily | Support Portal |

Response time is tracked from ticket creation (`created_at` UTC) to first substantive engineering triage in `#globex-tam-bridge` or ticket comment.

## 4. Service Credit Tiers (`15%` and `30%`) & 30-Day Claim Window
When verified Monthly Uptime falls below **99.95%**, Globex earns invoice credits as detailed in [`globex-sla-credits-pdf`](11_sla_credit_schedule.pdf):

| Verified Monthly Uptime % | Service Credit Percentage | Approximate Monthly Downtime (30-Day Month) |
| --- | --- | --- |
| `>= 99.95%` | 0% (Target Met) | `<= 21.6 minutes` |
| `99.50%` to `99.94%` | **15% invoice credit** | `21.7 minutes` to `3.6 hours` |
| `< 99.50%` | **30% invoice credit** | `> 3.6 hours` |

### 4.1 Claim Submission Window (`30 Calendar Days`)
Globex's account administrator must submit an SLA credit claim ticket within **30 calendar days** after the end of the affected billing month, attaching `glx-diag` bundles (`ibstat`, `kubectl describe pod`, `nccl-tests` logs). For example, an incident causing `99.85%` monthly uptime (`TKT-2007`) falls in the `99.50%–99.94%` tier and earns a **15% credit**.

## 5. Boundary of Responsibility & Excluded Events
Downtime caused by customer workload defects is excluded from SLA credit calculations:
1. **User-Code DataLoader Bottlenecks:** `WorkNCCL` / `Watchdog timeout` (`GLX-NCCL-003`) triggered by starved Python DataLoaders, unhandled segmentation faults on rank > 0, or misconfigured `NCCL_IB_GID_INDEX` env vars in custom containers.
2. **Undersized Container Shared Memory (`GLX-SHM-137`):** Exit code `137` OOMKills caused by omitting `emptyDir` `/dev/shm` mounts (`sizeLimit: 32Gi`) in user `PyTorchJob` manifests.
3. **Unthrottled Control-Plane Loops:** Automated scripts polling Kubernetes job endpoints above `3,000 RPM` (`ERR-429-THROTTLE`).
4. **Preemptible Spot Evictions:** Intentional spot H100 capacity reclamation on `Pro Monthly` workloads.
5. **Scheduled Fabric Maintenance:** Upgrades announced at least **72 hours** ahead in `#globex-tam-bridge`.

## 6. TAM Bridge Escalation, RCA & Disaster Recovery
- **30-Minute Automated Escalation:** Any P1 incident unacknowledged after 30 minutes auto-pages the Primary InfiniBand Fabric Lead and Dedicated Globex TAM simultaneously.
- **5-Day RCA Deliverable:** Every P1 outage receives a formal engineering RCA within 5 business days containing RDMA switch telemetry and preventative firmware patches.
- **Disaster Recovery:** Control-plane and Lustre metadata failover targets **15-minute RTO** and **1-minute RPO** per [`globex-rb-dr-pdf`](12_runbook_failover_dr.pdf).

## 7. Worked SLA Credit Example (`TKT-2007` Scenario)
Suppose Globex experienced 64 minutes of verified control-plane unavailability (`ERR-429-THROTTLE` gateway regression in `TKT-2004`) across a 30-day billing month (`43,200` minutes):
- `Monthly Uptime % = ((43,200 - 64) / 43,200) * 100 = 99.852%`.
- `99.852%` lies squarely in the **`99.50%–99.94%`** bracket of `globex-sla-v2`.
- Therefore, Globex is entitled to a **15% credit** on that month's affected cluster invoice, provided the `glx-diag` claim packet is submitted within **30 calendar days** of month-end.

## 8. Multi-Rack InfiniBand Probe Verification & Maintenance Governance
Northwind Cloud validates Globex cluster availability continuously using three independent telemetry signals across `us-west-2` and `eu-north-1`:
1. **Control-Plane API Synthetics:** 1-minute HTTPS probes against `k8s-api.globex.northwind.cloud/readyz` and `PyTorchJob` admission webhooks across multiple availability zones.
2. **InfiniBand Fabric Canary (`all_reduce_perf`):** Hourly non-intrusive 2-node RDMA latency/bandwidth checks on dedicated canary HCAs verifying zero `mlx5` link flaps or Subnet Manager failovers.
3. **Lustre MDS/OSS Health Probes:** 60-second POSIX `stat` and sequential write/read checks against `/mnt/lustre-ckpt` confirming metadata responsiveness under load.

### 8.1 Scheduled Maintenance Windows & Zero-Day Fabric Patches
- **Planned Upgrades (72-Hour Notice):** InfiniBand leaf-spine switch firmware upgrades, Mellanox OFED updates, and Lustre MDS failovers are announced at least **72 hours** in advance in `#globex-tam-bridge` and scheduled during agreed low-utilization maintenance windows.
- **Emergency Security Patches:** Critical Linux kernel, containerd, or Kubernetes API server CVE patches lasting under 10 minutes without terminating running `PyTorchJob` pods are excluded from downtime calculations.
- **TAM Bridge Continuity (`#globex-tam-bridge`):** Dedicated Technical Account Managers remain on rotation 24/7/365 to enforce the **1-hour P1 Critical**, **4-hour P2 High**, and **12-business-hour P3 Normal** SLA commitments across every Globex cluster.

## 9. Cross-Region Topology, Credit Caps & Audit Transparency
Globex Enterprise Systems operates primary clusters in `us-west-2` (Oregon) and `eu-north-1` (Stockholm), each backed by dual-plane Mellanox OFED 24.10 InfiniBand fabrics and dedicated Lustre NVMe arrays. Service credits issued under `globex-sla-v2` (`15%` for `99.50%–99.94%`, `30%` for `< 99.50%`) are capped at **30%** of the affected monthly cluster invoice, apply strictly against upcoming cluster invoices (never cash payouts), and exclude optional preview features or Spot H100 preemptions.

### 9.1 Monthly Uptime Verification & Dispute Resolution
1. Globex's `billing_admin` generates a redacted availability summary via `glx-diag sla-report --month YYYY-MM` and submits a ticket within **30 calendar days** of month-end.
2. Northwind Cloud Fabric SREs reconcile submitted `glx-diag` traces against internal `glx-npd` HCA link telemetry and Kubernetes API probe logs within 10 business days.
3. If an outage interval is contested, `#globex-tam-bridge` hosts a joint telemetry review within 5 business days of the determination so both engineering teams agree on exact verified downtime minutes.

### 9.2 Escalation Contacts & Duty Roster
- **Primary P1 Bridge (`1-hour SLA`):** `#globex-tam-bridge` (24/7 Fabric SRE + Dedicated TAM)
- **Secondary Executive Escalation (at T+30m unacknowledged):** InfiniBand Infrastructure Lead & VP Cluster Engineering
- **SLA Credit Billing Desk:** Submit `glx-diag` ticket within **30 calendar days** of month-end (`globex-sla-credits-pdf`), attaching exact UTC timestamps, affected `PyTorchJob` names, and Monthly Uptime calculations proving verified availability dropped below **99.95%** across multi-AZ or HA control planes. Approved `15%` (`99.50%–99.94%`) or `30%` (`< 99.50%`) credits apply automatically on the following monthly invoice cycle and exclude non-production dev sandboxes, preemptible spot nodes, and third-party public dataset mirror throttling.
