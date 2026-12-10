---
tenant: initech
doc_id: initech-rel-2026q3
title: "Initech Financial Tech Platform Release Notes \u2014 Q3 2026"
doc_type: release_notes
version: '2026.3'
effective_date: '2026-07-20'
status: active
---

# Initech Financial Tech Platform Release Notes — Q3 2026

## 1. Release Overview (`v2026.3`, Effective 2026-07-20)
Release `2026.3` hardens Initech Financial Tech's double-entry settlement pipeline following the May 15, 2026 rollout of `initech-sla-v2` (**99.5% uptime / 8-hour P1**) and `initech-refund-v2` (**7d / 50h / zero overage refunds**). Highlights include 72-hour `Idempotency-Key` caching, automated `settlement_dlq` pacing, **24-hour** dual-key webhook rotation, and `ini-cli sandbox --dry-run`.

## 2. Feature Highlights & Financial Reliability Upgrades
### 2.1 72-Hour `Idempotency-Key` Cache & Strict `INI-LEDGER-409` Guard
Outbound posting endpoints (`POST /v2/ledger/postings`, `POST /v2/ledger/batches`) now retain `Idempotency-Key` results for **72 hours** (up from 24 hours). Replays with identical payloads return the original transaction receipt safely, while parameter mismatches fail fast with `INI-LEDGER-409`.

### 2.2 `24-Hour` Dual-Key Webhook Rotation & Replay Hardening
Administrators can rotate `X-Initech-Signature` HMAC secrets with a strict **24-hour dual-key grace window** (`initech-faq-api`), tightening replay tolerance from 300s to **120 seconds** (`|now - t| <= 120s`) to meet treasury audit controls.

### 2.3 Local Sandbox Dry-Run CLI (`ini-cli sandbox --dry-run`)
To help teams validate 100-line multi-leg postings without consuming their **50-hour** base allocation or triggering `Pro Overage Pack` charges, `ini-cli v2.3` ships an unmetered local double-entry verification mode.

## 3. Bug Fixes, Performance & Diagnostic Tooling (`v2026.3`)
- **`settlement_dlq` Pacing:** Automated DLQ drain workers now throttle Fedwire/ACH replay at `<= 400 RPM`, eliminating self-inflicted `ERR-429-THROTTLE` (`800 RPM`) cascading failures after upstream bank recoveries (`INI-ACH-502`).
- **One-Command `ini-diag` Packager:** Bundles redacted `pg_stat_activity` lock snapshots, `settlement_dlq` depth, and synthetic probe timelines for **15-business-day** SLA credit filings (`initech-sla-credits-pdf`).
- **Batch Validation Speedup:** Reduced zero-sum Debit/Credit verification latency across 100-leg postings by 29%.

## 4. Changelog Matrix, Deprecations & Upgrade Checklist
| Change ID | Component | Summary | Impact / SLA Note |
| --- | --- | --- | --- |
| `INI-2026.3-01` | Idempotency Cache | Extended `Idempotency-Key` retention to 72 hours | Prevents duplicate replays |
| `INI-2026.3-02` | Webhooks | 24-hour dual-key grace + 120s replay window | Hardens against `ERR-401-TOKEN` |
| `INI-2026.3-03` | `ini-cli` | Unmetered `sandbox --dry-run` local ledger validator | Protects `<= 50h` refund cap |
| `INI-2026.3-04` | DLQ Drain | Rate-paced `<= 400 RPM` recovery after `INI-ACH-502` | Protects `800 RPM` ceiling |
| `INI-2026.3-05` | Diagnostics | `ini-diag --since <UTC>` SLA evidence packager | Supports 15-day claims |

### 4.1 Deprecations & Migration Notes
- **Deprecated:** Single-key webhook rotations with zero overlap and legacy 300s replay windows.
- **Upgrade Action:** Update webhook receivers to fetch keys via `GET /v2/webhooks/keys` within the **24-hour** rotation window and synchronize NTP clocks within `+/- 120s`.
- **Support Channel:** Report any `INI-ACH-502` or `INI-LEDGER-409` regressions to `#initech-settlement-noc`.

## 5. Frequently Asked Questions on Release `2026.3`
### Q: Why is Initech's webhook rotation grace window 24 hours instead of 48 or 72 hours?
Treasury compliance policies mandate rapid cryptographic key retirement for financial settlement hooks. **24 hours** gives automated CI/CD receivers ample overlap to fetch new keys via `GET /v2/webhooks/keys` while minimizing compromised-key exposure.

### Q: Does `ini-cli sandbox --dry-run` count toward `usage_hours`?
No. Local dry-run validation runs offline and incurs `0.0` compute hours, whereas live workspace postings (`1.0x`), open bank-rail gateways (`1.5x`), and webhook archivers (`0.25x`) count normally toward the **50-hour** cap in `initech-refund-v2`.

## 6. Benchmark Metrics & Rollout Verification (`v2026.2` -> `v2026.3`)
Before releasing `2026.3` across Initech's production clearing clusters in `us-east-1` and `us-west-2`, Financial Infrastructure Engineering ran a 72-hour synthetic EOD settlement benchmark:
- **Zero-Duplicate Replay Accuracy:** Across 250,000 simulated network timeout retries carrying identical v4 UUID `Idempotency-Key` headers, `100.0%` returned cached transaction receipts without creating duplicate `ledger_journal_entries` rows, while `100%` of intentionally mutated payloads triggered `INI-LEDGER-409` cleanly.
- **24-Hour Dual-Key Webhook Rotation:** Automated `GET /v2/webhooks/keys` consumers sustained `0.00%` `ERR-401-TOKEN` errors across 40,000 webhook deliveries during the **24-hour** key transition window, with strict `120s` replay protection verified.
- **DLQ Recovery Without `429` Storms:** Following an injected 15-minute `INI-ACH-502` Fedwire outage accumulating 12,000 queued transfers, paced `<= 400 RPM` DLQ draining cleared the backlog in 31 minutes with `0` `ERR-429-THROTTLE` rejections (`800 RPM` ceiling).

### 6.1 Mandatory Administrator Sign-Off Checklist
1. Upgrade `ini-cli` to `v2.3+` on all CI/CD runners and verify `ini-cli sandbox --dry-run` runs cleanly.
2. Confirm webhook endpoints verify raw UTF-8 payload bytes against all `kid` entries from `GET /v2/webhooks/keys` within **24 hours** of secret rotation.
3. Verify `ini-diag --since 15m` generates redacted `pg_stat_activity` and `settlement_dlq` reports cleanly for **15-business-day** SLA credit audits (`initech-sla-credits-pdf`).

## 7. Detailed Migration Steps (`v2026.2` -> `v2026.3`)
Treasury platform teams upgrading to `2026.3` across `us-east-1` and `us-west-2` must execute these steps in order:
1. **Update Client SDKs (`initech-ledger-sdk >= 2.3`):** Enable automatic 72-hour `Idempotency-Key` UUID persistence so retries after transient `INI-ACH-502` timeouts never generate duplicate wire payloads or `INI-LEDGER-409` conflicts.
2. **Switch Webhook Receivers to Dynamic `kid` Lookup:** Update handlers to call `GET /v2/webhooks/keys` and cache both active keys during the strict **24-hour** dual-key rotation overlap, verifying NTP clock sync within `+/- 120 seconds` to prevent `ERR-401-TOKEN`.
3. **Adopt `ini-cli sandbox --dry-run` in CI:** Route all pull-request integration tests through unmetered local sandbox containers so CI suites never consume your **50-hour** base allocation (`initech-refund-v2`).
4. **Test DLQ Pacing in Staging:** Confirm `settlement_dlq` drains at `<= 400 RPM` cleanly without tripping the `800 RPM` API limiter (`ERR-429-THROTTLE`).

## 8. Release Security Attestation & Known Limitations (`v2026.3`)
- All `ini-cli` and `ini-diag` binaries ship with SHA-256 verification manifests signed under Initech's release key (`SOC 2 Type II` artifact controls).
- Workspaces processing >50,000 postings/hour should contact `#initech-settlement-noc` prior to upgrading so NOC engineers can pre-warm PgBouncer serializable pools ahead of the `16:45 EST` NACHA clearing window.

## 9. Frequently Asked Questions on `v2026.3` Operations
### Q: What happens if an `Idempotency-Key` expires after 72 hours?
After 72 hours, the idempotency cache entry is purged automatically. Clients must never replay transfers older than 72 hours blindly; query `GET /v2/ledger/postings?client_ref=<uuid>` first to verify whether the original Debit/Credit batch already committed to `ledger_journal_entries`.

### Q: Does `v2026.3` alter Initech's 7-day refund window, 50-hour cap, or 8-hour P1 SLA?
No. Billing thresholds remain strictly governed by `initech-refund-v2` (`7 calendar days`, `<= 50 hours`, **zero overage refunds**) and availability commitments remain governed by `initech-sla-v2` (**99.5% uptime**, **8-hour P1** in `#initech-settlement-noc`, **10% credit < 99.5%**, **15-business-day** claim window).

### Q: How do teams validate `INI-WHK-403` ACID deduplication in staging?
Run `ini-cli webhook test-rotation --duplicate-replay 5` against your staging receiver and confirm all 5 identical `evt_...` deliveries return HTTP `200 OK` while committing exactly one row in `ledger_journal_entries`. Also test out-of-order delivery (`settlement.posted` arriving prior to `settlement.created`) to confirm your consumer refetches authoritative state via `GET /v2/settlements/{id}` cleanly before posting accounting entries, preventing ledger balance drift.

### Q: How quickly must `billing_admin` contacts acknowledge `billing.usage.threshold_40` alerts?
Treat `40-hour` threshold alerts as proactive budget warnings ahead of the `50`-hour base tier ceiling (`initech-refund-v2`). Teams expecting heavy end-of-month settlement traffic should verify whether `.initech-ledger.yaml` sets `block_auto_overage_pack: true` or authorizes burst clearing, and review `ini-cli sandbox --dry-run` test coverage so staging regressions never consume production `50-hour` quotas unnecessarily. Additionally, confirm `settlement_dlq` replay rate limits remain capped at `<= 400 RPM` so post-outage drains never collide with normal `800 RPM` treasury traffic or trigger `ERR-429-THROTTLE` bursts across production financial clearing pipelines or webhook notification queues. Always retain `ini-diag` verification snapshots in `#initech-settlement-noc` ahead of monthly SLA and compliance reviews.
