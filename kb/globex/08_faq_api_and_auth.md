---
tenant: globex
doc_id: globex-faq-api
title: Globex Enterprise Systems Scheduler API, Webhooks & Auth FAQ
doc_type: faq
version: '1.3'
effective_date: '2026-08-01'
status: active
---

# Globex Enterprise Systems Scheduler API, Webhooks & Auth FAQ

## 1. Control-Plane Rate Limits & `ERR-429-THROTTLE`
### Q: What is Globex's standard production control-plane API rate limit?
Standard `Growth Monthly` clusters enforce **3,000 requests per minute (RPM)** (`50 req/s` sustained) with a 10-second burst allowance of **2.0x** (`100 req/s`). Exceeding this ceiling returns HTTP `429 Too Many Requests` with error code `ERR-429-THROTTLE` and a `Retry-After` header.

### Q: Does `3,000 RPM` restrict NCCL RDMA traffic or Lustre I/O?
No. InfiniBand RDMA traffic (`mlx5_0`) and `/mnt/lustre-ckpt` checkpoint writes run on isolated data-plane fabric and never touch the HTTP control-plane rate limiter. `3,000 RPM` applies strictly to `k8s-api.globex.northwind.cloud` and `/v2/jobs/*` REST calls.

## 2. Webhook Signatures & 48-Hour Dual-Key Rotation Grace Window
### Q: How are Globex cluster webhooks signed?
Every webhook (`job.nccl.stalled`, `cluster.node.cordoned`, `billing.credit.issued`) carries an `X-Globex-Signature` header (`t=<unix>,kid=<key_id>,v1=<hmac_sha256_hex>`).

### Q: How long is Globex's webhook secret rotation grace window?
Globex enforces a **48-hour dual-key grace window** when rotating webhook signing secrets. Both the prior `kid` and new `kid` remain active for 48 hours; after 48 hours, requests verified only with the retired secret fail with `ERR-401-TOKEN`.

### Q: How do receivers verify signatures cleanly during rotation?
Fetch active keys from `GET /v2/webhooks/keys`, select the secret matching `kid=`, verify timestamp drift `|now - t| <= 300s`, and hash raw UTF-8 payload bytes using constant-time `hmac.compare_digest`.

## 3. Kubernetes OIDC, Short-Lived Kubeconfigs & SSH Bastion Auth
### Q: How do training engineers authenticate to GPU clusters?
Cluster access uses **OIDC short-lived kubeconfig tokens** (8-hour TTL) issued via Okta/Entra ID or hardware YubiKey WebAuthn assertions—never static long-lived `cluster-admin` service-account tokens.

### Q: How do we allow CI/CD pipelines (`GitHub Actions`) to submit `PyTorchJob` runs?
Use Workload Identity Federation (OIDC token exchange) bound to a scoped `job_submitter` Kubernetes Role that permits creating `PyTorchJob` manifests in `globex-train` without cluster-wide secret read privileges.

## 4. Workspace RBAC & Audit Trails
| Role | Submit `PyTorchJob` | Cordon `mlx5` Nodes | Billing & Refund Approvals | Audit Logs |
| --- | --- | --- | --- | --- |
| `ml_researcher` | Yes (`globex-train`) | No | No | Own job logs |
| `cluster_sre` | Yes | Yes | No | Full cluster events |
| `billing_admin` | No | No | View `ORD-*`, claim SLA credits, review refunds | Billing events |
| `security_auditor` | No | No | No | 365-day JSONL export |

## 5. Reference Error JSON & Python Client Backoff
```json
{
  "error": "ERR-429-THROTTLE",
  "message": "Cluster control plane exceeded 3000 RPM.",
  "retry_after_seconds": 2,
  "limit_rpm": 3000
}
```
Use `kubectl get --watch` or Informer caches rather than tight polling loops against `/v2/jobs/status` to stay well under `3,000 RPM`.

## 6. Webhook Verification Example & Replay Window (Python 3.12)
```python
import hashlib
import hmac
import time

def verify_globex_webhook(header: str, body: bytes, secrets: dict[str, bytes]) -> bool:
    kv = dict(part.split("=", 1) for part in header.split(","))
    ts = int(kv["t"])
    if abs(time.time() - ts) > 300:
        return False
    secret = secrets.get(kv["kid"])
    if secret is None:
        return False
    digest = hmac.new(secret, f"{ts}.".encode("utf-8") + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(digest, kv["v1"])
```
Keep both the outgoing and incoming `kid` entries loaded in `secrets` for the entire **48-hour dual-key grace window** to avoid `ERR-401-TOKEN` drops during secret rotation.

## 7. Frequently Asked Questions — Firewall, InfiniBand & Mutating Idempotency
### Q: Which outbound endpoints and ports must enterprise networks permit?
| Endpoint / Port | Protocol | Purpose | Required? |
| --- | --- | --- | --- |
| `k8s-api.globex.northwind.cloud:443` | HTTPS / TLS 1.3 | OIDC kubeconfig API & `/v2/jobs/*` control plane | Mandatory |
| `oidc.globex.northwind.cloud:443` | HTTPS / TLS 1.3 | 8-hour short-lived token issuance & GitHub WIF | Mandatory |
| `lustre-sync.globex.northwind.cloud:443` | HTTPS / TLS 1.3 | S3/Object checkpoint sync | Optional |
| `InfiniBand RDMA (internal cluster)` | RoCEv2 / IB | Inter-node `mlx5_0` collective AllReduce | Cluster-internal only |

### Q: How do `POST /v2/jobs` submissions avoid duplicate GPU cluster allocations on network retries?
Pass a UUID `Idempotency-Key` header on `POST /v2/jobs` and `POST /v2/reservations`. Keys are cached for 24 hours so transient HTTP 503 retries never launch duplicate 8-GPU `PyTorchJob` pods that would double-burn `usage_hours`.

### Q: What checklist resolves most Globex auth and rate-limit tickets?
1. Confirm OIDC token TTL (< 8 hours) and `job_submitter` RBAC role binding.
2. Replace `/v2/jobs/status` polling loops with Kubernetes Informer `--watch` streams to stay below **3,000 RPM** (`ERR-429-THROTTLE`).
3. Verify webhook receivers handle `kid=` dual-key lookup across the **48-hour** rotation window (`ERR-401-TOKEN`).
4. Ensure container images match host Mellanox **OFED 24.10** (`NCCL 2.22+`) and mount `32Gi` `/dev/shm`.

## 8. SDK Compatibility, InfiniBand PKey Partitioning & Rate-Limit Tuning
### Q: Which Python and Kubernetes SDK versions support Globex's 3,000 RPM Informer streams?
Use `globex-cluster-sdk >= 2.4` (`Python 3.12+` async `httpx`) or `kubernetes-client >= 31.0` configured with watch bookmarks (`allowWatchBookmarks=true`). Both clients honor `Retry-After` headers on `ERR-429-THROTTLE` and apply full-jitter exponential backoff up to 3 retries on transient `ERR-503-POOL` scheduler responses.

### Q: How does InfiniBand PKey partitioning isolate multi-tenant GPU traffic?
Each tenant cluster receives a dedicated hardware-enforced InfiniBand Partition Key (`PKey`) programmed into the Subnet Manager and host `mlx5` HCAs. Even if two customers share top-of-rack InfiniBand spine switches, RDMA Queue Pairs cannot address memory across PKey boundaries. Combined with strict SQL `tenant_id = 'globex'` filtering on control-plane databases, cross-tenant job or billing leakage is blocked at both hardware and application layers.

### Q: What happens if a CI job submits `PyTorchJob` requests using an expired 8-hour OIDC token?
The Kubernetes API gateway rejects the request immediately with HTTP `401` (`ERR-401-TOKEN`). Re-authenticate via `glx auth login --oidc` or refresh the GitHub Actions OIDC exchange token before retrying.

### Q: How do multi-region teams manage webhook endpoints across `us-west-2` and `eu-north-1`?
Both clusters deliver webhooks signed with the workspace's active `kid` HMAC-SHA256 keys (`X-Globex-Signature`). Register regional callback URLs (`POST /v2/webhooks/endpoints`) with explicit `region` tags so EU cluster alerts (`cluster.node.cordoned`, `job.nccl.stalled`) route locally without cross-region round-trips. Remember that rotated webhook secrets share a **48-hour dual-key grace window** across both regions simultaneously, and `GET /v2/webhooks/keys` returns the authoritative active key set for constant-time verification.

### Q: What TLS cipher suites and mTLS rules apply to `k8s-api.globex.northwind.cloud`?
All control-plane API endpoints enforce **TLS 1.3** (`TLS_AES_256_GCM_SHA384` / `TLS_CHACHA20_POLY1305_SHA256`) and reject TLS 1.1/1.2 clients cleanly. Internal service-to-service traffic between scheduler pods and Lustre metadata servers is likewise encrypted in transit.

### Q: How are API bearer tokens and webhook secrets audited for rotation compliance?
`security_auditor` accounts can query `GET /v2/audit/export?event_type=auth.key_rotated` to inspect every OIDC federation grant, 48-hour webhook secret rotation, and `ERR-401-TOKEN` validation failure across the past 365 days. Exports stream in signed JSONL format for SIEM ingestion, enabling automated alerts whenever stale consumers verify against retired webhook `kid` identifiers or exceed 8-hour OIDC token lifetimes. Cluster security teams should also confirm CI/CD Workload Identity Federation trust policies restrict `PyTorchJob` submissions strictly to signed release branches within the `globex-train` namespace, minimizing credential blast radius and guaranteeing zero cross-tenant access across shared InfiniBand clusters or billing APIs. Always rotate service webhook secrets smoothly across the 48-hour overlap window and verify `k8s-api` response codes during automated cluster deployment pipelines, keeping `ERR-401-TOKEN` and `ERR-429-THROTTLE` error rates at zero across production ML runs.
