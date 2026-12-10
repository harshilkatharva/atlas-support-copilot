---
tenant: globex
doc_id: globex-rel-2026q3
title: "Globex Enterprise Systems Platform Release Notes \u2014 Q3 2026"
doc_type: release_notes
version: '2026.3'
effective_date: '2026-08-15'
status: active
---

# Globex Enterprise Systems Platform Release Notes — Q3 2026

## 1. Release Overview (`v2026.3`, Effective 2026-08-15)
Following the August 1, 2026 transition to `globex-sla-v2` (**99.95% uptime / 1-hour P1 SLA**) and `globex-refund-v2` (**30d / 250 GPU hours**), release `2026.3` delivers automated InfiniBand HCA health fencing, `48-hour` dual-key webhook rotation, `NCCL 2.23` RoCE v2 auto-tuning, and Lustre checkpoint auto-tiering.

## 2. Key Engineering Capabilities
### 2.1 Automated `mlx5` HCA Link-Flap Detection & Node Cordoning
Cluster Node Problem Detector (`glx-npd v3.1`) now samples `ibstat` link counters every 10 seconds. Any node exhibiting `Physical state != LinkUp` or `> 10` symbol errors/minute is automatically tainted (`globex.io/ib-degraded=true:NoSchedule`) before new `PyTorchJob` pods schedule onto it—preventing cascading `GLX-NCCL-003` hangs.

### 2.2 `48-Hour` Dual-Key Webhook Rotation & OIDC Kubeconfig Federation
Administrators can rotate webhook HMAC secrets with a **48-hour dual-key grace window** (`globex-faq-api`) and enforce 8-hour OIDC kubeconfigs across all `Pro`, `Growth`, and `Enterprise` workspaces.

### 2.3 Lustre 10 TB Quota Watchdog & `glx-diag` Packager
Added automated Prometheus alerts at `8.5 TB` Lustre usage (`billing.lustre.threshold_85`) and launched `glx-diag --since <UTC>` to bundle redacted `ibstat`, `kubectl describe`, and `nccl-tests` artifacts for 30-calendar-day SLA credit claims.

## 3. Bug Fixes & Performance Benchmarks (`v2026.3`)
- **OFED/CUDA Container Preflight (`GLX-OFED-209`):** Added admission webhook validating container CUDA/OFED ABI tags against host Mellanox OFED `24.10`, cutting `ibv_reg_mr_iova2 failed` launch errors by 96%.
- **Shared Memory Admission Default (`GLX-SHM-137`):** Cluster admission mutator now warns when `PyTorchJob` pods lack explicit `/dev/shm` `emptyDir` mounts.
- **AllReduce Scaling Efficiency:** 128-GPU H100 `all_reduce_perf` bus bandwidth improved by 7.4% after enabling adaptive RoCE v2 GID indexing (`NCCL_IB_GID_INDEX=3`).

## 4. Deprecations & Upgrade Checklist
- **Deprecated:** Long-lived static `kubeconfig` client certificates (EOL `2027-02-01`; migrate to 8-hour OIDC tokens).
- **Removed:** Legacy `NCCL 2.18` runtime images; minimum supported image base is `NCCL 2.22+` with OFED `24.x`.
- **Escalation:** Report any `mlx5` tainting anomalies or `ERR-429-THROTTLE` bursts in `#globex-tam-bridge`.

## 5. Multi-Node Training Benchmark Results (`v2026.2` -> `v2026.3`)
Before releasing `2026.3` across `us-west-2` and `eu-north-1` production pods, Globex Cluster Engineering benchmarked a 128-GPU (16-node x 8x H100) `all_reduce_perf` suite and synthetic workload chaos test:
- **RDMA Bus Bandwidth:** RoCE v2 adaptive GID indexing (`NCCL_IB_GID_INDEX=3`) lifted 128-GPU `AllReduce` bus bandwidth from `298 GB/s` to `320.1 GB/s` (`+7.4%`) with zero `ibv_reg_mr_iova2 failed` (`GLX-OFED-209`) warnings.
- **Faulty HCA Quarantine Speed:** When engineering intentionally injected a 5% symbol-error storm on `node-gpu-014` (`mlx5_0`), `glx-npd v3.1` tainted the node within `12 seconds`, preventing subsequent `PyTorchJob` pods from hitting `WorkNCCL timeout` (`GLX-NCCL-003`).
- **Webhook Key Rotation Reliability:** Over 50,000 `job.nccl.stalled` webhook deliveries executed during a live **48-hour dual-key grace window** with `0` failed HMAC signatures (`ERR-401-TOKEN`).
- **Shared Memory Admission Diagnostics:** Warning mutators caught 14 customer manifests missing `32Gi` `/dev/shm` mounts prior to launch, cutting `GLX-SHM-137` (`Exit Code 137`) OOMKills by 88%.

## 6. Q3 2026 Changelog Summary & Upgrade Runbook
| Change ID | Component | Description | Target / Impact |
| --- | --- | --- | --- |
| `GLX-2026.3-01` | `glx-npd` | 10s `ibstat` link-flap sampler auto-taints degraded `mlx5` nodes | Prevents `GLX-NCCL-003` hangs |
| `GLX-2026.3-02` | Webhooks | 48-hour dual-key HMAC rotation via `GET /v2/webhooks/keys` | Zero-drop secret rotation |
| `GLX-2026.3-03` | Admission | Container CUDA/OFED 24.10 ABI & `/dev/shm` preflight checks | Blocks `GLX-OFED-209` / `137` |
| `GLX-2026.3-04` | Diagnostics | `glx-diag --since <UTC>` packager for `ibstat` + `nccl-tests` | Supports 30d SLA claims |
| `GLX-2026.3-05` | Lustre Quota | Alert at `8.5 TB` ahead of `10 TB` free baseline | Controls `usage_hours` |

### 6.1 Cluster Administrator Upgrade Steps
1. Upgrade `glx-npd` DaemonSet to `v3.1+` in staging (`globex-staging`) and verify `ibstat` metrics populate Prometheus.
2. Update `PyTorchJob` base container images to `nvcr.io/globex/pytorch:26.08-nccl2.23-ofed24.10`.
3. Configure `emptyDir` `/dev/shm` `32Gi` mounts across distributed training templates.
4. Rotate CI/CD kubeconfig issuance to 8-hour OIDC tokens ahead of the `2027-02-01` static certificate EOL.

## 7. Known Issues, Workarounds & Support Readiness (`v2026.3`)
- **RoCE v2 Multi-NIC Selection:** Nodes with dual `mlx5_0` / `mlx5_1` interfaces running custom container base images may default to GID index `0` (`RoCE v1`) unless `NCCL_IB_GID_INDEX=3` is explicitly exported in the `PyTorchJob` pod environment. Failure to set index `3` produces `NET/IB: read failed in ncclIbRoceGetVersionNum` (`GLX-OFED-209`).
- **Large Checkpoint Tarballs on Lustre:** Writing single-file tarballs > `500 GB` to a single Lustre OST degrades aggregate bandwidth. Set `lfs setstripe -c 8 /mnt/lustre-ckpt` on experiment directories to stripe checkpoints across 8 Object Storage Targets simultaneously.
- **Shared-Memory DaemonSet Conflict:** Ensure `ipcMode: host` is enabled only when pods run inside isolated single-tenant namespaces (`globex-train`); otherwise prefer `emptyDir` memory-backed `/dev/shm` (`sizeLimit: 32Gi`) to eliminate `GLX-SHM-137` (`Exit Code 137`) crashes safely.

## 8. Frequently Asked Questions on Release `2026.3`
### Q: Does `glx-npd v3.1` taint nodes while an active `PyTorchJob` is running?
No. `glx-npd` applies `NoSchedule` taints (`globex.io/ib-degraded=true:NoSchedule`) so healthy running pods are not abruptly killed mid-checkpoint unless physical HCA link state actually drops to `Down` (`GLX-NCCL-003`). Existing jobs finish or checkpoint cleanly while new pods avoid degraded hardware.

### Q: How long do both webhook keys remain active during `2026.3` key rotation?
Both old and new `kid` HMAC-SHA256 secrets stay valid simultaneously for **48 hours** (`globex-faq-api`), allowing rolling Kubernetes receiver deployments without `ERR-401-TOKEN` webhook drops.

### Q: How do we verify our cluster meets `globex-sla-v2` readiness after upgrading?
Run `glx-diag --since 15m` and execute a 2-node `nccl-tests` `all_reduce_perf` baseline job; confirm `ibstat` reports `State: Active` / `Physical state: LinkUp` across all scheduled nodes and archive the baseline output for future **30-calendar-day** SLA credit audits.

## 9. Q3 2026 Security, Driver & Telemetry Audit Matrix
| Component | Verified Version in `2026.3` | Security / Reliability Control |
| --- | --- | --- |
| Host Mellanox OFED | `24.10-1.1.4` | Validated by container admission webhook (`GLX-OFED-209`) |
| `glx-npd` DaemonSet | `v3.1.2` | 10s `ibstat` link-flap tainting (`globex.io/ib-degraded`) |
| NCCL Runtime | `v2.23.4` (`NCCL 2.22+` min) | `NCCL_IB_GID_INDEX=3` RoCE v2 default |
| Webhook Signatures | `v2` (`t=`, `kid=`, `v1=`) | 48-hour dual-key grace window (`ERR-401-TOKEN` protection) |
| Kubeconfig Auth | OIDC `8h` tokens | GitHub WIF supported; static certs EOL `2027-02-01` |

### 9.1 Escalation & Post-Upgrade Monitoring
After deploying `2026.3`, watch `glx_npd_ib_tainted_nodes_total` and `envoy_ratelimit_429_total` for 24 hours. Any unexpected `mlx5` taint or `ERR-429-THROTTLE` anomaly should be escalated immediately in `#globex-tam-bridge` with the generated `glx-diag` archive so Fabric SREs can meet Globex's **1-hour P1 SLA**.

### 9.2 Verified Release Checksums & Rollback Safety
All `glx-npd` DaemonSet container digests and `glx-diag` CLI binaries for `v2026.3` ship signed via Sigstore Cosign with transparency-log verification. If an edge cluster exhibits unexpected admission-webhook latency during `PyTorchJob` bursts, cluster SREs can toggle `admission_preflight_mode=warn` dynamically via Helm without draining active H100 training nodes or interrupting Lustre checkpoint writes. All Helm values and `glx-npd` rollback artifacts remain pinned in Globex's internal artifact registry for 180 days so any regional cluster can revert cleanly in under 5 minutes. Before signing off on production rollout in `us-west-2` and `eu-north-1`, SREs verify Prometheus `glx_npd_ib_tainted_nodes_total`, confirm `NCCL 2.23` RoCE v2 GID indexing passes `all_reduce_perf`, and archive a baseline `glx-diag` health snapshot for future 30-calendar-day SLA audits and incident post-mortems across all active GPU training partitions, confirming zero `GLX-OFED-209` or `GLX-SHM-137` container warnings remain in staging or production clusters before releasing multi-node research workloads onto the upgraded Mellanox OFED 24.10 fabric.
