---
tenant: soylent
doc_id: soylent-rel-2026q3
title: "Soylent Data Labs Platform Release Notes \u2014 Q3 2026"
doc_type: release_notes
version: '2026.3'
effective_date: '2026-09-10'
status: active
---

# Soylent Data Labs Platform Release Notes — Q3 2026

## 1. Release Overview (`v2026.3`, Effective 2026-09-10)
Following the September 1, 2026 rollout of `soylent-sla-v2` (**99.9% uptime / 2-hour P1**) and `soylent-refund-v2` (**14d tiered 10% admin fee Days 8–14 / <= 120h**), release `2026.3` ships `soylent-cli storage rehydrate`, automated `checksum.sha256` manifest verification (`SOY-MD5-422` prevention), and **96-hour** dual-key webhook rotation.

## 2. Feature Highlights & Genomics Reliability
### 2.1 `CHECK_ARCHIVE_AND_RESTORE` Cold-Tier Safety (`SOY-GLACIER-403`)
Added `soylent-cli storage head`, `rehydrate`, and `wait-restore` commands plus pre-built Nextflow subworkflows that detect `GLACIER` / `DEEP_ARCHIVE` FASTQ inputs prior to Fusion/aligner launch, preventing abrupt `InvalidObjectState` crashes.

### 2.2 Multipart `checksum.sha256` Manifest Verifier (`SOY-MD5-422`)
`soylent-cli manifest verify` validates staged FASTQ archives against sequencer-generated SHA-256 manifests instead of fragile multipart `<hash>-N` cloud ETags, and documents `nextflow run -resume -force-process STAGE_FASTQ` recovery.

### 2.3 `96-Hour` Dual-Key Webhook Rotation & `soy-diag` Packager
Extended webhook rotation grace windows to **96 hours** (`soylent-faq-api`) for multi-day cohort runs and shipped `soy-diag --since <UTC>` to package redacted sample-registry and orchestrator logs for **10-business-day** SLA credit claims.

## 3. Bug Fixes, Benchmarks & Upgrade Checklist
- **Fusion Cold-Bucket Guard (`SOY-FUSION-504`):** Nextflow plugin now logs an explicit warning when `fusion.enabled = true` points at archival prefixes instead of local `/scratch/nvme` staging.
- **Bulk Manifest Throughput:** `POST /v2/manifests/batch` processes 500 sample lanes per call cleanly within the `1,800 RPM` quota.
- **Upgrade Action:** Pin `soylent-cli >= 2.3` on sequencing runners and set `cleanup = true` in `nextflow.config` to conserve NVMe `/scratch` (`5 TB` free baseline).

## 4. Q3 2026 Changelog Matrix & Verification Benchmarks
| Change ID | Component | Summary | Impact / SLA Benefit |
| --- | --- | --- | --- |
| `SOY-2026.3-01` | Storage CLI | `soylent-cli storage head`, `rehydrate`, `wait-restore` | Eliminates `SOY-GLACIER-403` crashes |
| `SOY-2026.3-02` | Integrity | `soylent-cli manifest verify` (`checksum.sha256`) | Replaces fragile ETag `md5sum` checks |
| `SOY-2026.3-03` | Fusion Guard | Explicit warning when Fusion streams cold buckets | Prevents `SOY-FUSION-504` / `gzip` EOF |
| `SOY-2026.3-04` | Webhooks | Extended **96-hour** dual-key HMAC rotation grace | Supports multi-day cohort runs |
| `SOY-2026.3-05` | Diagnostics | `soy-diag --since <UTC>` packager | Supports **10-business-day** SLA claims |

### 4.1 Benchmark Results (`v2026.2` -> `v2026.3`)
Before releasing `2026.3` across `us-east-1` and `eu-central-1` sequencing clusters, Soylent Bio-Infrastructure Engineering executed a 1,000-sample `nf-core/sarek` validation suite:
- **Zero Abrupt Cold-Tier Failures:** Pre-staging `CHECK_ARCHIVE_AND_RESTORE` caught `100%` of archived FASTQ inputs prior to compute allocation, preventing wasted GPU/CPU hours and surfacing clear `Standard` (`3–5h`) / `Bulk` (`5–12h`) restoration ETAs.
- **Multipart Upload Integrity:** `soylent-cli manifest verify` validated `42 TB` of multipart `.fastq.gz` streams with `0` false `SOY-MD5-422` failures.
- **96-Hour Key Rotation Reliability:** Multi-day cohort webhook receivers sustained `0.00%` `ERR-401-TOKEN` drops across 96-hour rotation tests.

### 4.2 Detailed Migration Steps (`v2026.2` -> `v2026.3`)
1. Upgrade `soylent-cli` to `v2.3+` across Nextflow runner images and workstation bastions.
2. Add `CHECK_ARCHIVE_AND_RESTORE` and `FASTQ_CHECK_INTEGRITY` stages ahead of alignment processes.
3. Configure `fusion { enabled = false }` and `stageInMode = 'copy'` for cold-storage cohorts (`SOY-FUSION-504` prevention), keeping `-work-dir` on NVMe `/scratch` with `cleanup = true`.
4. Update webhook consumers to query `GET /v2/webhooks/keys` across the **96-hour** rotation overlap window and validate `soy-diag --since 15m` output ahead of any **10-business-day** SLA claim reviews.

## 5. Frequently Asked Questions on Release `2026.3`
### Q: Does `v2026.3` change Soylent's Day 8–14 10% refund admin fee or 120-hour cap?
No. All refund rules remain strictly governed by `soylent-refund-v2` (**14 calendar days**, **100% Days 0–7**, **90% / 10% admin fee Days 8–14**, **<= 120 pipeline hours**, `status == "paid"`), and all SLA rules remain governed by `soylent-sla-v2` (**99.9% uptime**, **2-hour P1** in `#soylent-pipeline-sre`, **10%/25% credits**, **10-business-day** claim window).

## 6. Known Issues, Workarounds & Support Readiness (`v2026.3`)
- **Glacier Restore Polling Backoff:** When polling `soylent-cli storage wait-restore` across cohorts of >200 FASTQ pairs, keep `storage head` polling intervals at `>= 60 seconds` or subscribe to the `storage.rehydrate.ready` webhook (`X-Soylent-Signature` **96-hour** rotation grace) so polling scripts never trip the `1,800 RPM` API quota (`ERR-429-THROTTLE`).
- **Cached Corrupt Staging Tasks (`SOY-MD5-422`):** If a pipeline originally crashed mid-download prior to `v2026.3` and cached a truncated `.fastq.gz` inside `/scratch/nvme`, run `nextflow run main.nf -resume -force-process STAGE_FASTQ` once after upgrading `soylent-cli` so `FASTQ_CHECK_INTEGRITY` re-fetches clean objects verified against `checksum.sha256`.
- **Fusion Cold-Storage Warning:** `Lab Scale` teams processing active `Standard`-tier cohorts may continue using Fusion streaming (`20 TB` NVMe scratch), whereas mixed `Glacier`/`Deep Archive` cohorts MUST set `fusion { enabled = false }` and `stageInMode = 'copy'` (`SOY-FUSION-504`).

### 6.1 Post-Upgrade Verification Checklist
1. Run `soylent-cli storage head` on a sample archive key and confirm `StorageClass` reporting matches object lifecycle rules.
2. Run `soylent-cli manifest verify --manifest checksum.sha256` on a test cohort to confirm zero multipart ETag false positives.
3. Confirm webhook consumers pull both active `kid` keys from `GET /v2/webhooks/keys` across the **96-hour** grace window (`ERR-401-TOKEN` protection).
4. Confirm `soy-diag --since 15m` generates a redacted sample-registry and orchestrator diagnostic tarball cleanly for **10-business-day** SLA audits.

## 7. Security Attestation, Deprecations & End-of-Year Rollout Notes (`v2026.3`)
- **Signed CLI Releases:** All `soylent-cli` and `soy-diag` artifacts ship with SHA-256 verification manifests and Sigstore Cosign signatures under Soylent's release provenance key (`SOC 2 Type II` artifact controls).
- **Deprecated ETag-Only Verification:** Comparing multipart `<hash>-N` ETags against local `md5sum` is deprecated and replaced across all `nf-core` wrapper pipelines by `soylent-cli manifest verify` (`checksum.sha256`).
- **Deprecated Single-Key Webhook Rotation:** Single-key rotation with zero overlap is scheduled for removal on `2026-12-31`; all webhook consumers must adopt `GET /v2/webhooks/keys` dual-key resolution across the **96-hour** grace window (`soylent-faq-api`).
- **Support Escalations:** Any `SOY-GLACIER-403`, `SOY-FUSION-504`, `SOY-MD5-422`, or `ERR-503-POOL` anomalies encountered during Q3 rollout should include a `soy-diag --since 1h` archive and escalate directly to `#soylent-pipeline-sre` (**2-hour P1 SLA**).

## 8. Detailed Troubleshooting Cross-Reference (`v2026.3`)
| Symptom | Likely Root Cause | CLI Verification Command | Resolution Reference |
| --- | --- | --- | --- |
| `HTTP 403 InvalidObjectState` | FASTQ in `GLACIER` / `DEEP_ARCHIVE` | `soylent-cli storage head --key <path>` | `soylent-cli storage rehydrate --tier Standard` (`SOY-GLACIER-403`) |
| `gzip: unexpected end of file` | Fusion lazy-stream on cold bucket | Inspect `nextflow.config` `fusion.enabled` | Disable Fusion; set `stageInMode = 'copy'` (`SOY-FUSION-504`) |
| `md5sum` != ETag `<hash>-N` | Multipart ETag compared directly | `soylent-cli manifest verify` | Check `checksum.sha256`; run `nextflow -resume -force-process` (`SOY-MD5-422`) |
| `HTTP 401 ERR-401-TOKEN` | Receiver missed key rotation | `GET /v2/webhooks/keys` | Load active `kid` secrets within **96-hour** grace (`soylent-faq-api`) |
| `HTTP 429 ERR-429-THROTTLE` | Polling exceeded `1,800 RPM` | Check `Retry-After` response header | Batch manifests (`500`/call) & subscribe to `storage.rehydrate.ready` |

Following these Q3 operational guardrails keeps sequencing labs well inside the `120`-hour compute ceiling (`soylent-refund-v2`) and preserves clean `soy-diag` audit bundles for **10-business-day** SLA claim reviews. Lab leads should archive this upgrade checklist inside team Nextflow template repositories and verify `soylent-cli storage head` permissions across all active S3 buckets before scheduling production clinical or cohort runs. Confirm `soy-diag` exports validate cleanly and ensure all team webhooks read both active `kid` secrets during the 96-hour rotation grace period, avoiding missed pipeline completion or Glacier rehydration callbacks during multi-day cohort runs. Also confirm `cleanup = true` and `stageInMode = 'copy'` remain configured in shared `nextflow.config` templates across all active sequencing teams and staging repositories.
