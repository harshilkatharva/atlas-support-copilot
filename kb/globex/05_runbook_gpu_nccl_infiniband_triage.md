---
tenant: globex
doc_id: globex-rb-incident
title: Globex Enterprise Systems Kubernetes GPU, NCCL & InfiniBand Triage Runbook
doc_type: runbook
version: '1.2'
effective_date: '2026-08-01'
status: active
---

# Globex Enterprise Systems Kubernetes GPU, NCCL & InfiniBand Triage Runbook

## 1. Distributed Training Cluster Architecture
Globex Enterprise Systems runs synchronous multi-node LLM and multimodal training workloads on **Kubernetes `PyTorchJob`** clusters equipped with 8x H100 SXM5 GPUs per node, dual 400Gbps **InfiniBand / RoCE v2** HCAs (`mlx5_0`, `mlx5_1`), NVLink intra-node interconnects, and high-throughput `/mnt/lustre-ckpt` storage. Diagnosing collective stalls requires correlating Kubernetes pod lifecycles, NCCL debug logs, and low-level InfiniBand RDMA diagnostics.

## 2. Diagnostic Environment Variables (Always Inject First)
Before reproducing any collective hang or fabric fault, inject the following variables into the `PyTorchJob` container spec:
```yaml
env:
  - name: NCCL_DEBUG
    value: "INFO"
  - name: NCCL_DEBUG_SUBSYS
    value: "INIT,ENV,NET,COLL"
  - name: TORCH_DISTRIBUTED_DEBUG
    value: "DETAIL"
```

## 3. Critical Error Codes & Symptoms Matrix
| Error Code / Pattern | Layer | Root Cause | Immediate Action / Fix |
| --- | --- | --- | --- |
| `GLX-NCCL-003` (`NCCL Error 3` / `WorkNCCL timeout`) | App / Fabric | Collective stalled by starved PyTorch DataLoader, dead peer rank, or Lustre hang | Check peer pods for OOMKilled; verify `ibstat` and `ib_write_bw` |
| `GLX-OFED-209` (`ibv_reg_mr_iova2 failed`) | Container / OFED | CUDA/NCCL base image mismatch with host NVIDIA Driver & OFED stack, or wrong `NCCL_IB_GID_INDEX` | Align container CUDA/OFED version; set explicit RoCE v2 `NCCL_IB_GID_INDEX` |
| `GLX-SHM-137` (Exit Code `137` / `NCCL Error 6`) | K8s / IPC | Container OOMKilled due to undersized `/dev/shm` (`64MB` Docker default) | Mount `emptyDir` `sizeLimit: 32Gi` at `/dev/shm` or set `ipcMode: host` |
| `ERR-429-THROTTLE` | Control Plane | Scheduler/telemetry polling burst exceeds `3,000 RPM` limit (`TKT-2004`) | Add backoff jitter; inspect `k8s-api` ingress burst counters |
| `ERR-503-POOL` | GPU Scheduler | Control-plane worker saturation or multiple `mlx5` nodes cordoned | Drain unhealthy nodes; scale `gpu-scheduler-proxy` replicas |
| `ERR-401-TOKEN` | Webhook / Auth | Rotated HMAC key past `48h` dual-key grace window or stale kubeconfig | Sync active `kid` secrets from `/v2/webhooks/keys` |

## 4. Phase 1 — Isolate Pod States & Shared Memory (`GLX-SHM-137`)
1. Check worker pod placement and exit codes across the training group:
   ```bash
   kubectl -n globex-train get pods -l app=nccl-worker -o wide
   kubectl -n globex-train describe pod <errored-worker-pod>
   ```
2. Look specifically for **Exit Code `137`** (`OOMKilled`) or `255`. Note that `NCCL Error 6: remote process exited` on Rank 0 is almost always a secondary symptom of Rank `k` hitting `OOMKilled` (`137`).
3. Verify `/dev/shm` sizing in the pod spec. NCCL intra-node IPC fails abruptly under default 64MB `/dev/shm`:
   ```yaml
   spec:
     containers:
       - name: trainer
         securityContext:
           ipcMode: host
         volumeMounts:
           - mountPath: /dev/shm
             name: dshm
     volumes:
       - name: dshm
         emptyDir:
           medium: Memory
           sizeLimit: 32Gi
   ```

## 5. Phase 2 — InfiniBand Fabric Health (`ibstat` & `ib_write_bw`)
If NCCL falls back to `NET/Socket` or emits `WorkNCCL timeout` (`GLX-NCCL-003`) or `NET/IB: read failed in ncclIbRoceGetVersionNum` (`GLX-OFED-209`):
1. Query physical HCA link status on suspected nodes:
   ```bash
   ibstat
   ibstatus
   dmesg | grep -i infiniband
   journalctl -k | grep -i mlx5
   ```
   Confirm `State: Active` and `Physical state: LinkUp`. If a port reads `Down` or `Initializing`, cordon the node (`kubectl cordon <node>`) and escalate in `#globex-tam-bridge` within the **1-hour P1 SLA**.
2. Bypass PyTorch completely and run raw RDMA bandwidth verification between Node A and Node B:
   ```bash
   # Node A (Server)
   ib_write_bw -d mlx5_0 -i 1 -p 18515
   # Node B (Client)
   ib_write_bw -d mlx5_0 -i 1 -p 18515 <Node-A-IP>
   ```
3. Run isolated `nccl-tests` (`all_reduce_perf`) forcing pure InfiniBand network traversal (disabling NVLink/SHM shortcuts) to separate fabric faults from application code:
   ```yaml
   env:
     - name: NCCL_P2P_DISABLE
       value: "1"
     - name: NCCL_SHM_DISABLE
       value: "1"
     - name: NCCL_IB_DISABLE
       value: "0"
   ```

## 6. Phase 3 — `ERR-429-THROTTLE` Control-Plane Bursts (`TKT-2004` Pattern)
When Globex clusters encounter `ERR-429-THROTTLE` spikes while staying below their nominal `3,000 RPM` quota (for example, `TKT-2004` P1 outage in the EU cluster):
1. Classify immediately as **P1 Critical** (1-hour first response in `#globex-tam-bridge` per `globex-sla-v2`).
2. Check Envoy/API Gateway token-bucket shard health in `eu-north-1` (`glx_gateway_ratelimit_redis_latency_ms`).
3. Verify whether an edge Envoy rate-limit sync failure miscounted bursts across multiple worker pods, returning false `429` rejections.
4. Temporarily bypass strict burst enforcement (`ratelimit_mode=shadow`) for `globex` while rolling Envoy config pods, and attach `glx-diag` logs for any subsequent 30-day SLA credit review.

## 7. Phase 4 — Diagnosing `GLX-OFED-209` & RoCE v2 GID Index Mismatches
When training jobs fail during `ncclCommInitRank` with `ibv_reg_mr_iova2 failed: Invalid argument` (`GLX-OFED-209`) or `NET/IB: read failed in ncclIbRoceGetVersionNum`:
1. Compare container userspace `libibverbs` / CUDA version against the host node's Mellanox OFED release (`ofed_info -s` and `nvidia-smi`). All Globex production clusters run host **OFED `24.10`** requiring container images built on `NCCL 2.22+`.
2. Inspect active RoCE v2 GID entries on the host HCA (`show_gids`) and verify `NCCL_IB_GID_INDEX` matches the RoCE v2 IPv4 interface (typically index `3` on `mlx5_0`):
   ```bash
   show_gids | grep -E "DEV|RoCE v2"
   export NCCL_IB_GID_INDEX=3
   ```
3. Check container `memlock` ulimits (`ulimit -l` must be `unlimited`) so Queue Pairs (`ibv_create_qp`) can pin DMA memory regions cleanly.

## 8. Phase 5 — `ERR-503-POOL`, `ERR-401-TOKEN` & Escalation Flow
- **For `ERR-503-POOL`:** Check `gpu-scheduler-proxy` pod logs and verify whether >20% of `mlx5` nodes were tainted by `glx-npd`. Scale `gpu-scheduler-proxy` replicas and verify `k8s-api` etcd latency (`< 25ms`). If control-plane APIs fail across availability zones for >= 5 minutes, execute [`globex-rb-dr-pdf`](12_runbook_failover_dr.pdf) (**15-minute RTO / 1-minute RPO**).
- **For `ERR-401-TOKEN`:** Inspect `X-Globex-Signature` `kid=` headers on failing cluster webhooks; confirm receivers load both old and new secrets during the **48-hour dual-key grace window** (`globex-faq-api`) and that OIDC kubeconfig tokens have not exceeded their 8-hour TTL.

```text
[Globex Incident]
 ├── 1. Control-plane API returning ERR-429-THROTTLE (<3000 RPM) or ERR-503-POOL?
 │    └── YES -> P1 (1h SLA in #globex-tam-bridge). Check Envoy shards / DR (15m RTO).
 ├── 2. Collective hang (GLX-NCCL-003) or Exit 137 (GLX-SHM-137)?
 │    └── YES -> Check kubectl describe pod for OOMKilled & /dev/shm 32Gi mount;
 │               run ibstat & ib_write_bw -d mlx5_0; test pure IB via nccl-tests.
 └── 3. ibv_reg_mr_iova2 failed (GLX-OFED-209)?
      └── YES -> Align container image to OFED 24.10 / NCCL 2.22+ and set NCCL_IB_GID_INDEX=3.
```

## 9. Lustre Checkpoint Mount Stalls & Post-Triage Verification
If multi-node jobs freeze during `torch.save` on `/mnt/lustre-ckpt` without throwing `GLX-OFED-209`:
1. Run `lfs df -h /mnt/lustre-ckpt` and `lctl ping <mds-nid>` from a trainer pod to distinguish OST/MDS saturation from InfiniBand link flaps.
2. Check whether workspace usage crossed `10 TB` without tiering (`glx-tiering.yaml`), or if an unindexed 10,000-shard checkpoint directory caused MDS metadata lock contention.
3. Confirm `glx-diag --since 1h` archives `ibstat`, `lfs df`, and `kubectl describe pod` cleanly before paging `#globex-tam-bridge` (**1-hour P1 SLA**).
4. After remediation, execute a 2-node `nccl-tests` `all_reduce_perf` validation pass (`>= 300 GB/s` bus bandwidth) prior to releasing queued production training jobs.
5. For any multi-rack outage exceeding 21.6 minutes in a 30-day cycle (`< 99.95%` availability), archive the `glx-diag --since <UTC>` output bundle so `billing_admin` can attach verified `ibstat` and `k8s-api` logs inside the **30-calendar-day** SLA credit claim window (`globex-sla-credits-pdf`).
6. Document the confirmed root cause (`GLX-NCCL-003`, `GLX-OFED-209`, `GLX-SHM-137`, or `ERR-429-THROTTLE`) in `#globex-tam-bridge` before closing the incident ticket and confirm all tainted `mlx5` nodes are cleared or drained cleanly. Ensure post-incident RCA notes capture pod exit codes, `ibstat` link states, and Lustre MDS health so engineering prevents repeat stalls across future training runs.
