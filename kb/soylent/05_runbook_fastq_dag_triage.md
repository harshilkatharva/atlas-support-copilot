---
tenant: soylent
doc_id: soylent-rb-incident
title: Soylent Data Labs Nextflow FASTQ, Cold Storage & Replica Lag Triage Runbook
doc_type: runbook
version: '1.2'
effective_date: '2026-09-01'
status: active
---

# Soylent Data Labs Nextflow FASTQ, Cold Storage & Replica Lag Triage Runbook

## 1. Genomics Sequencing & Pipeline Storage Architecture
Soylent Data Labs orchestrates **Nextflow (`nf-core/sarek`, `nf-core/rnaseq`)** pipelines over multi-terabyte `.fastq.gz` sequencing datasets backed by tiered object storage (`Standard`, `Glacier`, `Deep Archive`), local NVMe `/scratch` staging, and a PostgreSQL Sample Registry (`soylent_registry`) tracking sample manifests, `checksum.sha256` digests, and pipeline DAG state.

## 2. Error Code Catalog & Immediate Action Matrix
| Error Code | Layer | Root Cause Signature | Immediate Mitigation |
| --- | --- | --- | --- |
| `SOY-GLACIER-403` | Cold Storage Tier | HTTP 403 `InvalidObjectState` accessing FASTQ in `GLACIER` / `DEEP_ARCHIVE` | Run `soylent-cli storage rehydrate --tier Standard`; wait `OngoingRequest: false` |
| `SOY-MD5-422` | Checksum / Staging | Multipart ETag `<hash>-N` compared vs local `md5sum`, or corrupt `-resume` cache | Verify against sequencer `checksum.sha256`; run `nextflow run -resume -force-process` |
| `SOY-FUSION-504` | POSIX Fusion Mount | `ENOTSUP` or `gzip: unexpected end of file` lazy-streaming archived FASTQ | Disable Fusion for cold buckets; stage inputs to local NVMe `/scratch` |
| `ERR-503-POOL` | Sample Registry DB | PostgreSQL replica lag `> 30 min` starving read endpoints (`TKT-4006`) | Fence lagging replica, promote warm standby, page `#soylent-pipeline-sre` |
| `ERR-429-THROTTLE` | Ingestion API | Sample metadata burst exceeds `1,800 RPM` token bucket | Batch manifest uploads; apply full-jitter backoff |
| `ERR-401-TOKEN` | Auth / Webhooks | Expired API token or webhook key past `96h` dual-key grace window | Fetch active `kid` keys from `/v2/webhooks/keys` |

## 3. Playbook A — `SOY-GLACIER-403` (FASTQ Files Trapped in Archival Tier)
**Symptom:** Nextflow pipeline crashes immediately during `STAGE_FASTQ` channel initialization with HTTP `403 InvalidObjectState` (`SOY-GLACIER-403`). Object storage cannot stream cold-tier objects directly.

### Step-by-Step Resolution
1. Inspect the object storage class on the input sample key:
   ```bash
   soylent-cli storage head --bucket soylent-genomics-prod --key runs/sample_R1.fastq.gz
   ```
   Look for `"StorageClass": "GLACIER"` or `"DEEP_ARCHIVE"`.
2. Initiate upstream rehydration (`Standard`: `3–5 hours`, `Bulk`: `5–12 hours`, `Expedited`: `1–5 minutes` billed at `0.5x`/TB):
   ```bash
   soylent-cli storage rehydrate --bucket soylent-genomics-prod      --key runs/sample_R1.fastq.gz --days 7 --tier Standard
   ```
3. Poll headers until `OngoingRequest: false` returns before launching Nextflow:
   ```bash
   soylent-cli storage wait-restore --key runs/sample_R1.fastq.gz
   ```
4. **Preventive Architecture:** Always include a `CHECK_ARCHIVE_AND_RESTORE` pre-stage process in Nextflow workflows so archived samples halt gracefully with restoration ETA instead of crashing downstream aligners.

## 4. Playbook B — `SOY-MD5-422` (Multipart ETags & Corrupt `-resume` Cache)
**Symptoms:** `FASTQ_CHECK_INTEGRITY` fails with `SOY-MD5-422` or `fastp` / `FastQC` throws `gzip: unexpected end of file`.
1. **Understand Multipart ETags vs. Manifest Checksums:** Multi-gigabyte FASTQ files uploaded via multipart transfers have cloud ETags formatted `<hex>-N` (where `N` is part count), which NEVER equal single-stream local `md5sum`. Always validate against the sequencer-generated `checksum.sha256` manifest (`soylent-cli manifest verify`).
2. **Clear Corrupt Nextflow `-resume` Staging Cache:** If an earlier failed run cached a truncated file inside `-work-dir`, running `nextflow run -resume` reuses the bad artifact. Force clean re-execution of the staging task:
   ```bash
   nextflow run main.nf -resume -force-process STAGE_FASTQ
   ```
3. Never point Nextflow `-work-dir` at an aggressive archival bucket lifecycle path; keep `-work-dir` on local NVMe `/scratch`.

## 5. Playbook C — `SOY-FUSION-504` (POSIX Fusion Streaming Failures)
When Fusion POSIX mounts attempt on-demand lazy reads over archived or partially restored objects, `zcat` and `FastQC` crash with `ENOTSUP` (`SOY-FUSION-504`):
1. Disable Fusion lazy streaming on cold-tier input channels in `nextflow.config`:
   ```groovy
   fusion {
     enabled = false
   }
   process {
     stageInMode = 'copy'
     scratch = '/scratch/nvme'
   }
   ```
2. Confirm `CHECK_ARCHIVE_AND_RESTORE` has moved all objects to `Standard` tier prior to staging into `/scratch/nvme`.

## 6. Playbook D — `ERR-503-POOL` Sample Registry Replica Lag (`TKT-4006` Pattern)
**Trigger:** Primary PostgreSQL replica lag exceeds `30 minutes`, causing `ERR-503-POOL` on sample-registry read endpoints (`TKT-4006`). Under `soylent-sla-v2`, this is a **P1 Critical** incident (**2-hour** first response in `#soylent-pipeline-sre`).
1. Check replication lag and active vacuum/checkpoint locks:
   ```sql
   SELECT client_addr, state, extract(epoch FROM replay_lag) AS lag_seconds
   FROM pg_stat_replication;
   ```
2. Fence the lagging read replica from PgBouncer read pools immediately so traffic routes to healthy low-lag replicas or primary.
3. Scale warm standby read replicas and verify `replay_lag < 30 seconds`.
4. If the primary cluster fails across availability zones, initiate DR failover per [`soylent-rb-dr-pdf`](12_runbook_failover_dr.pdf) (**20-minute RTO / 5-minute RPO**).

## 7. `ERR-429-THROTTLE`, `ERR-401-TOKEN` & Triage Flow
- **For `ERR-429-THROTTLE`:** Ingestion API enforces **1,800 RPM**. Batch sample metadata registrations (`POST /v2/manifests/batch`) instead of calling `POST /v2/samples` per lane.
- **For `ERR-401-TOKEN`:** Verify webhook consumers support Soylent's **96-hour** dual-key rotation grace window (`GET /v2/webhooks/keys`).

```text
[Soylent Alert]
 ├── 1. ERR-503-POOL or registry replica lag > 30 min?
 │    └── YES -> P1 (2h SLA in #soylent-pipeline-sre). Fence replica; DR 20m RTO / 5m RPO.
 ├── 2. HTTP 403 InvalidObjectState (SOY-GLACIER-403) or Fusion ENOTSUP (SOY-FUSION-504)?
 │    └── YES -> Rehydrate to Standard (wait OngoingRequest: false); disable Fusion, stage /scratch.
 └── 3. Checksum fail or gzip EOF (SOY-MD5-422)?
      └── YES -> Compare checksum.sha256 (not <hash>-N ETag); run nextflow -resume -force-process.
```

## 8. Recommended Nextflow Defensive Architecture (`CHECK_ARCHIVE_AND_RESTORE`)
To permanently prevent abrupt `SOY-GLACIER-403`, `SOY-FUSION-504`, and `SOY-MD5-422` failures in production genomics pipelines, structure every `nf-core` wrapper workflow with three defensive stages:
1. **`CHECK_ARCHIVE_AND_RESTORE`:** Inspect object storage class via `soylent-cli storage head`. If any FASTQ resides in `GLACIER` or `DEEP_ARCHIVE`, trigger `soylent-cli storage rehydrate --tier Standard` and exit gracefully with an actionable restoration ETA (`Standard: 3–5h`, `Bulk: 5–12h`, `Expedited: 1–5m`) rather than crashing downstream tools.
2. **`FASTQ_CHECK_INTEGRITY`:** Validate staged local `/scratch/nvme` `.fastq.gz` files against sequencer-provided `checksum.sha256` manifests (never raw multipart `<hash>-N` cloud ETags) prior to launching `BWA-MEM2`, `STAR`, or `GATK`.
3. **Isolate `-work-dir` Storage:** Keep Nextflow's `-work-dir` on non-archival NVMe `/scratch` (`5 TB` free baseline, `cleanup = true`), never inside an object bucket lifecycle prefix that migrates intermediate `.bam` files to Glacier mid-run.

### 8.1 Post-Incident Sign-Off Checklist for `#soylent-pipeline-sre`
Before closing any P1/P2 incident (`TKT-4006` replica lag or `ERR-503-POOL` stall):
- Confirm `pg_stat_replication` `replay_lag < 30s` across all active read replicas.
- Confirm `soy-diag --since <UTC>` captured redacted sample-registry and orchestrator logs for any **10-business-day** SLA credit review (`soylent-sla-credits-pdf`).
- Verify `checksum.sha256` manifests pass `100%` on resumed cohorts.

### 8.2 Common Pitfalls in Genomics Support Escalations
1. **Confusing Cloud Multipart ETags with Local `md5sum` (`SOY-MD5-422`):** Never tell a bioinformatician to re-upload a 60 GB `.fastq.gz` simply because the S3 ETag ends in `-12`. Instruct them to validate `checksum.sha256` via `soylent-cli manifest verify` and re-run `nextflow run -resume -force-process STAGE_FASTQ` if an earlier truncated staging task was cached.
2. **Leaving POSIX Fusion Active on Glacier Objects (`SOY-FUSION-504`):** Remind researchers that POSIX Fusion requires `Standard`-tier random-access reads (`OngoingRequest: false`). When processing cold cohorts, set `fusion.enabled = false` and `stageInMode = 'copy'` into `/scratch/nvme` after rehydration completes.
3. **Treating `TKT-4006` Replica Lag as Client Error:** Replica lag `> 30 minutes` causing `ERR-503-POOL` on `/v2/samples/*` is a **P1 Critical** server incident (`2-hour` SLA in `#soylent-pipeline-sre`) requiring immediate PgBouncer replica fencing, standby promotion (`20m RTO / 5m RPO`), and `soy-diag` evidence archiving for any subsequent **10-business-day** SLA credit review under `soylent-sla-v2` (`99.9%` uptime, `10%/25%` credit tiers). Ensure all standby read replicas verify `replay_lag < 30s` and `pg_stat_replication` health before rejoining PgBouncer read pools, and confirm `nextflow run -resume` tasks complete integrity validation cleanly without leaving orphaned staging files in `/scratch/nvme` or stale `-work-dir` partial objects across sequencing clusters and shared storage mounts.
