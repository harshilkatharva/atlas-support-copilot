---
tenant: soylent
doc_id: soylent-faq-api
title: Soylent Data Labs Ingestion API, Webhooks & Auth FAQ
doc_type: faq
version: '1.3'
effective_date: '2026-09-01'
status: active
---

# Soylent Data Labs Ingestion API, Webhooks & Auth FAQ

## 1. Ingestion Rate Limits (`1,800 RPM` / `ERR-429-THROTTLE`)
### Q: What is Soylent's default production API rate limit?
Standard `Lab Pro` workspaces enforce **1,800 requests per minute (RPM)** (`30 req/s` sustained) with a 10-second burst allowance of **1.5x** (`45 req/s`). Exceeding `1,800 RPM` returns HTTP `429` (`ERR-429-THROTTLE`) with a `Retry-After` header.

### Q: How do high-throughput sequencing labs stay under `1,800 RPM`?
Register flowcell sample manifests in bulk via `POST /v2/manifests/batch` (up to 500 lanes per call) rather than calling `POST /v2/samples` per FASTQ pair.

## 2. Webhook Signatures & 96-Hour Dual-Key Rotation Grace Window
### Q: How are Soylent pipeline webhooks signed?
Every webhook (`pipeline.run.completed`, `storage.rehydrate.ready`, `billing.usage.threshold_100`) includes `X-Soylent-Signature: t=<unix>,kid=<key_id>,v1=<hmac_sha256_hex>`.

### Q: How long is Soylent's webhook secret rotation grace window?
Because genomics runs frequently span multi-day cohort schedules, **Soylent provides an extended 96-hour (4-day) dual-key grace window** when rotating webhook signing secrets. Both the old `kid` and new `kid` remain active for **96 hours**; after hour 96, retired keys trigger `ERR-401-TOKEN`.

### Q: How should webhook receivers verify payloads?
Fetch active keys via `GET /v2/webhooks/keys`, validate timestamp drift `|now - t| <= 300s`, and hash raw UTF-8 body bytes with `hmac.compare_digest`.

## 3. Storage Pre-Signed URLs, SSO & RBAC Roles
### Q: How do sequencing instruments upload `.fastq.gz` files securely?
Instruments request short-lived TLS 1.3 pre-signed multipart upload URLs (`1-hour TTL`) and upload an accompanying `checksum.sha256` manifest (`SOY-MD5-422` verification).

| RBAC Role | Launch Nextflow Runs | Rehydrate Glacier | Approve Refunds & SLA Claims | Audit Exports |
| --- | --- | --- | --- | --- |
| `bio_analyst` | Read-only | No | No | Own run logs |
| `pipeline_lead` | Yes | Yes | No | Pipeline events |
| `billing_admin` | Summary metrics | No | View `ORD-*`, claim SLA credits, review refunds | Billing events |
| `security_auditor` | No | No | No | 365-day JSONL export |

## 4. Reference Python Webhook Verifier & Error Payload
```python
import hashlib
import hmac
import time

def verify_soylent_webhook(header: str, raw_body: bytes, keys: dict[str, bytes]) -> bool:
    kv = dict(item.split("=", 1) for item in header.split(","))
    ts = int(kv["t"])
    if abs(time.time() - ts) > 300:
        return False
    secret = keys.get(kv["kid"])
    if secret is None:
        return False
    digest = hmac.new(secret, f"{ts}.".encode("utf-8") + raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(digest, kv["v1"])
```
```json
{
  "error": "ERR-429-THROTTLE",
  "message": "Workspace soylent exceeded 1800 RPM ingestion limit.",
  "retry_after_seconds": 3,
  "limit_rpm": 1800
}
```

## 5. Frequently Asked Questions — Checksums, Pre-Signed URLs & SDKs
### Q: Why did `md5sum` fail against the object-store ETag (`SOY-MD5-422`) on a 40 GB FASTQ upload?
Object stores compute multipart ETags as `<md5_of_parts>-N` (where `N` is part count), which intentionally differs from a single-stream local `md5sum`. Always validate sequencing integrity against the sequencer-generated `checksum.sha256` manifest via `soylent-cli manifest verify`, and run `nextflow run -resume -force-process STAGE_FASTQ` if an interrupted run cached a truncated file in `-work-dir`.

### Q: Which outbound ports and endpoints must lab firewalls allow?
| Endpoint / Port | Protocol | Service | Required? |
| --- | --- | --- | --- |
| `nf-api.soylent.northwind.cloud:443` | HTTPS / TLS 1.3 | Nextflow orchestrator & `/v2/samples/*` APIs | Mandatory |
| `storage.soylent.northwind.cloud:443` | HTTPS / TLS 1.3 | 1h pre-signed FASTQ uploads & Glacier rehydration | Mandatory |
| `audit.soylent.northwind.cloud:443` | HTTPS / TLS 1.3 | 365-day JSONL audit log export | Optional |

### Q: Which Python SDK handles `1,800 RPM` backoff and `Idempotency-Key` retries?
Use `soylent-bio-sdk >= 2.4` (`Python 3.12+` async `httpx`). It attaches v4 UUID `Idempotency-Key` headers on `POST /v2/pipelines/runs`, honors `Retry-After` headers on `ERR-429-THROTTLE`, and retries transient `ERR-503-POOL` responses up to 3 times with full jitter.

### Q: What checklist resolves most Soylent API, auth, and upload tickets?
1. Confirm webhook receivers pull all active `kid` keys from `GET /v2/webhooks/keys` inside Soylent's **96-hour** dual-key grace window and keep NTP skew within `+/- 300 seconds` (`ERR-401-TOKEN`).
2. Register flowcells via `POST /v2/manifests/batch` (up to 500 lanes/call) to stay under **1,800 RPM** (`ERR-429-THROTTLE`).
3. Confirm FASTQ objects are restored (`OngoingRequest: false`) before launching Nextflow (`SOY-GLACIER-403`).
4. Disable POSIX Fusion streaming on cold buckets (`SOY-FUSION-504`) and validate `checksum.sha256` manifests (`SOY-MD5-422`).

## 6. Frequently Asked Questions — Sample Registry, Idempotency & Audit Exports
### Q: How do `POST /v2/pipelines/runs` submissions prevent duplicate Nextflow cohort launches on timeouts?
Attach a deterministic v4 UUID `Idempotency-Key` header on `POST /v2/pipelines/runs` and `POST /v2/storage/rehydrate`. Keys are cached for 24 hours so network retries return the existing `run_id` safely without spawning duplicate 32-vCPU `BWA-MEM2` clusters that would double-burn `usage_hours` toward the `120`-hour cap.

### Q: How are Nextflow `-work-dir` permissions and S3 pre-signed URLs secured?
Pre-signed FASTQ upload URLs use **TLS 1.3**, expire strictly after **1 hour**, and scope exclusively to the workspace's isolated object prefix (`s3://soylent-genomics-prod/tenants/soylent/...`). When SSO (`SAML 2.0` / `OIDC`) is active on `Lab Pro` or `Lab Scale`, `pipeline_lead` and `billing_admin` users authenticate with hardware MFA before rehydrating cold archives, rotating webhook secrets, or approving refund drafts.

### Q: What HTTP status codes map to Soylent's operational error codes?
- `401 ERR-401-TOKEN`: Expired bearer token or webhook HMAC key older than the **96-hour** dual-key grace window (`GET /v2/webhooks/keys`).
- `403 SOY-GLACIER-403`: Object in `GLACIER` or `DEEP_ARCHIVE` (`InvalidObjectState`); run `soylent-cli storage rehydrate` and wait for `OngoingRequest: false`.
- `422 SOY-MD5-422`: Corrupt staging file or multipart ETag `<hash>-N` compared incorrectly against `md5sum`; verify `checksum.sha256`.
- `429 ERR-429-THROTTLE`: Exceeded **1,800 RPM** (`Lab Pro`) sustained ingestion limit; use `POST /v2/manifests/batch`.
- `503 ERR-503-POOL`: Sample-registry replica lag `> 30 min` (`TKT-4006`); page `#soylent-pipeline-sre` (**2-hour P1 SLA**).
- `504 SOY-FUSION-504`: POSIX Fusion streaming attempted on unhydrated objects; disable Fusion and stage to `/scratch/nvme`.

### Q: How do sequencing labs audit FASTQ checksum verifications and webhook rotations?
`security_auditor` users export 365 days of tamper-evident JSONL logs via `GET /v2/audit/export?days=365`, filtering by `event_type=manifest.verified`, `event_type=storage.rehydrate`, `event_type=auth.key_rotated`, or `event_type=refund.approval_decision`.

### Q: What TLS cipher suites and upload size limits apply to pre-signed FASTQ uploads?
All upload endpoints require **TLS 1.3** (`TLS_AES_256_GCM_SHA384` / `TLS_CHACHA20_POLY1305_SHA256`), support multipart chunks up to `5 GB` per part (`5 TB` max object size), and require an accompanying `checksum.sha256` manifest entry before Nextflow pipelines stage the dataset (`SOY-MD5-422`).

### Q: How do sequencing instruments authenticate `POST /v2/manifests/batch` calls?
Each Illumina/PacBio ingestion agent receives a scoped `pipeline_lead` OAuth2/OIDC client token (`4-hour TTL`) restricted to its assigned lab workspace prefix. Tokens cannot read foreign tenant registries (`acme`, `globex`, `initech`), and every ingestion burst respects the **1,800 RPM** (`Lab Pro`) or **3,600 RPM** (`Lab Scale`) rate ceiling with `Retry-After` jittered backoff. Always verify webhook handlers accept both active `kid` keys across the **96-hour** rotation overlap window to eliminate `ERR-401-TOKEN` drops. Additionally, configure `nextflow.config` clients to honor `Retry-After` backoff headers cleanly and run `soylent-cli manifest verify` before registering batch lanes via `POST /v2/manifests/batch` so upstream ingestion pipelines stay resilient against transient network glitches and checksum anomalies. Keep 1-hour pre-signed URL generation decoupled from long-running Glacier restore tasks (`SOY-GLACIER-403`) so upload tokens never expire mid-staging, and always verify `OngoingRequest: false` before kicking off `nextflow run` on large clinical sequencing batches, ensuring seamless pipeline execution without `SOY-GLACIER-403` interruptions or expired upload manifests across active lab cohorts and automated ingestion runners, while preserving strict `tenant_id='soylent'` data isolation across every API call.
