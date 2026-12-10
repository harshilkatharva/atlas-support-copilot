---
tenant: globex
doc_id: globex-rel-2026q4
title: "Globex Enterprise Systems Platform Release Notes \u2014 Q4 2026"
doc_type: release_notes
version: '2026.4'
effective_date: '2026-10-20'
status: active
---

# Globex Enterprise Systems Platform Release Notes — Q4 2026

## 1. Release Overview (`v2026.4`, Effective 2026-10-20)
Release `2026.4` delivers sub-15-minute regional control-plane and Lustre metadata failover (**15m RTO / 1m RPO**), launches `3,000 RPM` Envoy shadow-mode burst protection to prevent false `ERR-429-THROTTLE` lockouts, and introduces per-job GPU cost attribution exports.

## 2. Active-Active Subnet Manager & `15m RTO / 1m RPO` Failover
- **Recovery Time Objective (RTO):** **15 minutes** for Kubernetes GPU scheduler control-plane and Lustre MDS failover (`globex-rb-dr-pdf`).
- **Recovery Point Objective (RPO):** **1 minute** via synchronous etcd snapshots and cross-AZ Lustre checkpoint metadata replication.
- **Zero-Drop Envoy Rate-Limiter Sync:** Upgraded control-plane Redis rate-limit shards with Raft consensus so transient shard elections never emit spurious `ERR-429-THROTTLE` HTTP 429s to `PyTorchJob` controllers.

## 3. GPU Cost Attribution & Refund Guardrail Tooling
- **Real-Time GPU Burn Webhook:** Fires `billing.usage.threshold_200` when a new monthly order crosses `200` of its `250` GPU compute hours (`globex-refund-v2`).
- **Automated `glx-diag sla-report`:** Computes exact monthly cluster availability across `k8s-api` and `mlx5` probes for **30-calendar-day** SLA credit claims (`15%` / `30%` tiers).
- **365-Day Audit Export:** Exports immutable JSONL logs covering job launches, node cordons, webhook rotations, and human-approved refund drafts.

## 4. Compatibility Matrix & Upgrade Guidance
| Component | Minimum Supported | EOL of Previous Major | Notes |
| --- | --- | --- | --- |
| `glx-npd` | `v3.1+` | `v2.x` EOL `2027-01-31` | Auto-taints `mlx5` link drops |
| `NCCL` Runtime | `2.22+` (`2.23` rec.) | `2.18` EOL `2026-11-30` | Aligns with OFED `24.10` |
| `glx-diag` CLI | `v2.4+` | Rolling | Required for 30d SLA claims |
| Auth Flow | OIDC 8h tokens | Static certs EOL `2027-02-01` | Enforces RBAC least privilege |

For migration assistance or P1 bridge support, page `#globex-tam-bridge` (**1-hour P1 SLA**).

## 5. Q4 2026 Failover Game-Day Drill (`15m RTO / 1m RPO` Validation)
During October 2026, Globex SREs executed a live control-plane and Lustre MDS failover exercise in `eu-north-1` across 256 active H100 GPUs running checkpointed `PyTorchJob` pretraining:
- **T+00:00:** Simulated primary AZ etcd quorum loss and primary Lustre MDS unavailability; `#globex-tam-bridge` paged within 90 seconds.
- **T+00:03:** Verified standby etcd snapshot lag at `22 seconds` (well under the **1-minute RPO**).
- **T+00:08:** Promoted standby control-plane API and failed over Lustre MDS pair to AZ-b.
- **T+00:11:** Re-pointed `k8s-api.globex.northwind.cloud` VIP; Raft-backed Envoy `3,000 RPM` rate-limit shards initialized cleanly with zero false `ERR-429-THROTTLE` rejections.
- **T+00:13:** `nccl-tests` 2-node `all_reduce_perf` smoke check passed at `319 GB/s` bus bandwidth, and training jobs resumed from latest Lustre checkpoints—completing recovery 2 minutes inside the **15-minute RTO** commitment.

## 6. Q4 2026 Changelog & Operator Action Checklist
| Change ID | Subsystem | Summary | Operational Benefit |
| --- | --- | --- | --- |
| `GLX-2026.4-01` | DR / Control Plane | Active-warm etcd + Lustre MDS failover automation | **15m RTO / 1m RPO** |
| `GLX-2026.4-02` | API Gateway | Raft consensus across Envoy `3,000 RPM` rate-limit shards | Eliminates false `429` bursts |
| `GLX-2026.4-03` | Cost Controls | `billing.usage.threshold_200` alert webhook (`200/250h`) | Protects `globex-refund-v2` cap |
| `GLX-2026.4-04` | SLA Reporting | `glx-diag sla-report` monthly uptime & credit calculator | Streamlines 30d credit claims |
| `GLX-2026.4-05` | Audit Export | 365-day signed JSONL audit exports (jobs, cordons, refunds) | SOC 2 Type II compliance |

### 6.1 Action Items for Cluster Leads
1. Configure `billing.usage.threshold_200` webhook consumers to notify research leads before new monthly orders cross `250` GPU hours.
2. Enable `glx-tiering.yaml` (`alert_at_tb: 8.5`) on Lustre scratch volumes to prevent `0.1x` TB-hour over-retention billing.
3. Verify `glx-diag v2.4+` is installed on bastion hosts for 1-command `ibstat` + `ib_write_bw` troubleshooting.

## 7. Detailed Upgrade & Verification Procedure (`v2.3` -> `v2026.4`)
Cluster administrators rolling out `2026.4` in `us-west-2` or `eu-north-1` should execute the following staged upgrade plan:
1. **Upgrade Bastion CLI Tooling:** Install `glx-diag v2.4+` and confirm `glx-diag sla-report --month 2026-11` returns valid multi-AZ uptime calculations (`99.95%` target under `globex-sla-v2`).
2. **Enable Quota Early-Warning Webhooks:** Subscribe `#globex-tam-bridge` or FinOps Slack relays to `billing.usage.threshold_200` so teams receive automated alerts before crossing `250` GPU compute hours (`globex-refund-v2`).
3. **Verify Envoy Raft Rate-Limit Health:** Confirm all three `ratelimit-redis` pods in `globex-gateway` report `raft_role=leader/follower` healthy with `< 2 ms` p99 sync latency, ensuring legitimate `3,000 RPM` Informer traffic never hits false `ERR-429-THROTTLE` errors.
4. **Validate Lustre Checkpoint Tiering:** Apply `.glx-tiering.yaml` (`workspace_free_tb: 10`, `alert_at_tb: 8.5`) and verify scheduled S3 archival completes cleanly overnight.

## 8. Frequently Asked Questions on Release `2026.4`
### Q: What happens to running `PyTorchJob` GPU pods if the control-plane etcd fails over within 15 minutes?
Active worker pods running on healthy compute nodes continue executing RDMA collectives uninterrupted during control-plane failover. Once the standby API server promotes within **15 minutes (RTO)** and restores the latest **1-minute RPO** etcd snapshot, Kubernetes reconciles pod statuses cleanly without restarting healthy ranks.

### Q: Does `v2026.4` change Globex's 30-day / 250-hour refund policy or 30-day SLA credit claim window?
No. Active billing rules remain governed by `globex-refund-v2` (**30 calendar days**, **<= 250 GPU hours**, **15-day** dedicated pod cancellation notice) and `globex-sla-v2` (**99.95% uptime**, **1-hour P1 SLA**, **15%/30% credits**, **30-calendar-day** claim window).

### Q: Where are 365-day JSONL audit exports retrieved for quarterly security reviews?
`security_auditor` and `billing_admin` users download signed JSONL audit exports directly from `GET /v2/audit/export?days=365`, covering job launches, `glx-npd` node taints, webhook rotations, and human-approved refund decisions.

## 9. Q4 2026 Deprecations, End-of-Life Calendar & Verification Checklist
### 9.1 Upcoming End-of-Life Milestones
- **`2026-11-30`:** `NCCL 2.18` base images blocked by admission controller (`GLX-OFED-209` prevention).
- **`2027-01-31`:** `glx-npd v2.x` DaemonSets retired; clusters must run `v3.1+`.
- **`2027-02-01`:** Long-lived static `kubeconfig` certificates disabled; all users and CI pipelines must use 8-hour OIDC tokens or Workload Identity Federation.

### 9.2 Cluster Sign-Off Checklist for `v2026.4`
Before closing Q4 maintenance change tickets, verify all four checks:
1. Run `glx-diag sla-report --month 2026-11` and confirm clean output against the **99.95%** uptime target (`globex-sla-v2`).
2. Confirm `billing.usage.threshold_200` alerts deliver to your FinOps Slack/webhook endpoint with valid **48-hour** `kid=` HMAC signatures.
3. Validate `lfs df -h /mnt/lustre-ckpt` shows `< 10 TB` active scratch after `.glx-tiering.yaml` overnight archival.
4. Confirm `#globex-tam-bridge` escalation contacts are current for 24/7 **1-hour P1** incident response.
5. Verify Envoy Raft rate-limit metrics (`envoy_ratelimit_429_total`) remain zero during 3,000 RPM Informer watch stress tests and archive the baseline `glx-diag` bundle in your cluster runbook repo for future **30-calendar-day** SLA claim audits.
6. Confirm `PyTorchJob` failure-recovery templates point to `/mnt/lustre-ckpt` striped across 8 OSTs (`lfs setstripe -c 8`) and retain `<= 10 TB` active scratch so jobs resume within the **15-minute RTO** / **1-minute RPO** disaster recovery window without incurring `0.1x` TB-hour Lustre over-retention charges.
7. Confirm OIDC short-lived kubeconfig rotation (`8-hour TTL`) and `48-hour` dual-key webhook verification are tested across both `us-west-2` and `eu-north-1` staging clusters before the February 2027 static certificate retirement deadline, and retain exported JSONL audit logs for compliance verification and quarterly security sampling across all Globex clusters.
8. Confirm `#globex-tam-bridge` PagerDuty schedules and Lustre `8.5 TB` alert thresholds remain verified across every active research workspace prior to launching large-scale multi-node Q4 foundation training runs, ensuring uninterrupted 24/7 **1-hour P1** coverage, rapid **15-minute RTO** failover readiness, and accurate GPU cost tracking across all `Starter`, `Pro`, `Growth`, and `Enterprise` cluster allocations.
