---
tenant: initech
doc_id: initech-rel-2026q4
title: "Initech Financial Tech Platform Release Notes \u2014 Q4 2026"
doc_type: release_notes
version: '2026.4'
effective_date: '2026-10-25'
status: active
---

# Initech Financial Tech Platform Release Notes — Q4 2026

## 1. Release Overview (`v2026.4`, Effective 2026-10-25)
Release `2026.4` completes automated ACID-verified disaster recovery drills (**60m RTO / 15m RPO**), launches `40-hour` quota early-warning alerts (`block_auto_overage_pack`) to prevent unintentional `Pro Overage Pack` purchases, and adds immutable 365-day regulatory journal audit exports.

## 2. ACID-Verified Disaster Recovery (`60m RTO / 15m RPO`)
- **Recovery Time Objective (RTO):** **60 minutes** to promote standby ledger PostgreSQL clusters, verify zero unbalanced journal batches, and resume NACHA/Fedwire gateway transmissions (`initech-rb-dr-pdf`).
- **Recovery Point Objective (RPO):** **15 minutes** maximum unshipped transaction window, reconciled automatically against bank settlement acknowledgments before re-enabling external clearing queues.
- **Automated Zero-Sum Preflight:** Standby promotion runs `ini-cli journal verify --all-open` before opening `/v2/ledger/postings` to traffic, guaranteeing zero partial Debit/Credit commits.

## 3. Overage Prevention & Refund Guardrail Controls
Because `initech-refund-v2` strictly prohibits refunds on `Pro Overage Pack` ($450) and orders exceeding `50` compute hours:
- **40-Hour Warning Webhook (`billing.usage.threshold_40`):** Alerts `billing_admin` at 80% of the 50-hour base inclusion.
- **Hard Auto-Overage Opt-Out:** Setting `block_auto_overage_pack: true` in `.initech-ledger.yaml` prevents automatic burst pack provisioning until an admin explicitly authorizes it.
- **Automated `ini-diag sla-report`:** Calculates monthly availability against the **99.5%** SLA (`216` min monthly budget) for **15-business-day** credit submissions (`10%` tier).

## 4. Q4 2026 Changelog, Compatibility & Drill Summary
| Change ID | Subsystem | Summary | Compliance / SLA Benefit |
| --- | --- | --- | --- |
| `INI-2026.4-01` | Disaster Recovery | Standby promotion + `journal verify` preflight | **60m RTO / 15m RPO** |
| `INI-2026.4-02` | Billing Guardrails | `40h` usage alert + `block_auto_overage_pack` | Prevents non-refundable overages |
| `INI-2026.4-03` | SLA Reporting | `ini-diag sla-report` monthly uptime calculator | Simplifies 15-day claims |
| `INI-2026.4-04` | Audit Exports | 365-day signed JSONL regulatory ledger exports | SOC 2 Type II & financial audits |

### 4.1 October 2026 Failover Game-Day Summary
During the Q4 failover drill across 800 simulated clearing accounts:
- **T+00:00:** Primary `us-east-1` ledger DB fenced cleanly; `#initech-settlement-noc` paged.
- **T+00:11:** Standby WAL lag verified at `6 minutes` (within **15-minute RPO**).
- **T+00:28:** `ini-cli journal verify --all-open` confirmed `0` unbalanced batches across 1.4M rows.
- **T+00:44:** Fedwire & NACHA gateways resumed `settlement_dlq` drain at `400 RPM`—completing recovery 16 minutes ahead of the **60-minute RTO** commitment.

## 5. Operator Action Checklist & Compatibility FAQ
1. Upgrade `ini-cli` and `ini-diag` to `v2.4+` on all treasury CI runners.
2. Enable `block_auto_overage_pack: true` in `.initech-ledger.yaml` if staging workloads should pause rather than buy non-refundable `Pro Overage Pack` bursts.
3. Confirm webhook consumers handle **24-hour** dual-key rotation and `120s` replay windows (`ERR-401-TOKEN` prevention).
4. Verify `#initech-settlement-noc` escalation contacts remain current for **8-hour P1** incident response.

## 6. Q4 2026 Compatibility Matrix & End-of-Life Schedule
| Component | Minimum Supported | Previous EOL Date | Operational Requirement |
| --- | --- | --- | --- |
| `ini-cli` / `ini-diag` | `v2.3+` (`v2.4` rec.) | `v2.1` EOL `2027-01-31` | Adds `sandbox`, `journal verify`, `sla-report` |
| `Idempotency-Key` Cache | `72h` retention | `24h` retired `2026-07-20` | Mandatory v4 UUID on mutating `POST` |
| Webhook Signature | `v2` (`120s` replay) | `300s` window retired | Strict **24-hour** dual-key rotation grace |
| Ledger Schema | Append-only v2 | Mutable v1 retired | Zero-sum `SUM(debits)=SUM(credits)` |

## 7. Frequently Asked Questions on Release `2026.4`
### Q: What happens if a NACHA batch misses the `16:45 EST` cutoff during a 60-minute DR failover?
Any batch staged after `16:45 EST` is held safely inside `settlement_dlq` with its original `Idempotency-Key` and transmitted on the next banking day's opening window while emitting `settlement.deferred` webhooks (`initech-rb-dr-pdf`).

### Q: Does `v2026.4` change Initech's 7-day refund window, zero-overage policy, or 99.5% SLA?
No. All refund rules remain strictly governed by `initech-refund-v2` (**7 calendar days**, **<= 50 hours**, `paid`, **zero overage refunds**) and all SLA rules remain governed by `initech-sla-v2` (**99.5% uptime**, **8-hour P1 SLA** via `#initech-settlement-noc`, **10% credit < 99.5%**, **15-business-day** claim window).

### Q: How do security auditors verify human approval comments and ledger changes?
`security_auditor` and `billing_admin` accounts fetch signed 365-day JSONL trails via `GET /v2/audit/export?days=365`, linking every `approval_id`, human `approve`/`reject` rationale, `idempotency_key`, and journal reversal entry.

## 8. Detailed Customer Rollout & Verification Guide (`v2026.4`)
Before closing Q4 financial infrastructure upgrade tickets, treasury engineering leads should verify all five readiness items:
1. **Validate `block_auto_overage_pack: true`:** Confirm `.initech-ledger.yaml` prevents unapproved `Pro Overage Pack` ($450) purchases and routes `billing.usage.threshold_40` alerts to `#initech-settlement-noc` before crossing the `50`-hour ceiling (`initech-refund-v2`).
2. **Confirm DR Verification Tooling:** Install `ini-cli v2.4+` and verify `ini-cli journal verify --all-open` passes with `0` unbalanced Debit/Credit batches.
3. **Test `ini-diag sla-report`:** Run `ini-diag sla-report --month 2026-11` under a `billing_admin` key and confirm monthly uptime calculates cleanly against the **99.5%** SLA (`216.0` min/month threshold, **10%** credit tier, **15-business-day** filing deadline).
4. **Verify Webhook Rotation Automation:** Run `ini-cli webhook test-rotation` to ensure receivers handle **24-hour** dual-key overlap and `120s` replay checks without `ERR-401-TOKEN`.
5. **Confirm NOC Escalation Roster:** Validate 24/7 PagerDuty contacts in `#initech-settlement-noc` for **8-hour P1** incident response and **60-minute RTO / 15-minute RPO** failover sign-offs.

## 9. Q4 2026 Release Audit Summary & Post-Upgrade Monitoring
Following Q4 rollout, treasury SREs monitor four key Prometheus dashboards for 48 hours across `us-east-1` and `us-west-2`:
1. `initech_ledger_unbalanced_batches_total`: Must remain strictly `0` before and after `ini-cli journal verify --all-open`.
2. `initech_settlement_dlq_depth`: Confirms `INI-ACH-502` queued batches drain smoothly at `<= 400 RPM` without hitting `ERR-429-THROTTLE` (`800 RPM`).
3. `initech_webhook_401_total`: Verifies all webhook receivers complete key rotation cleanly inside the strict **24-hour** dual-key grace window (`ERR-401-TOKEN` protection).
4. `initech_billing_threshold_40_alerts_total`: Tracks early-warning notifications dispatched when monthly workspaces approach `40` of `50` included hours under `initech-refund-v2` (`block_auto_overage_pack: true`).

### 9.1 End-of-Year Financial Readiness Sign-Off
Once all four dashboards remain green across two consecutive `16:45 EST` NACHA clearing cycles and `ini-diag sla-report` produces verified availability metrics against the `99.5%` SLA (`216.0` min monthly budget), close the Q4 maintenance ticket and archive the signed JSONL audit export (`GET /v2/audit/export?days=365`).

### 9.2 Cross-Reference of Active Initech Governance Documents
- **Active Refund Policy:** `initech-refund-v2` (**7 calendar days**, **<= 50 hours**, `paid`, **zero overage refunds**)
- **Active SLA Policy:** `initech-sla-v2` (**99.5% uptime**, **8-hour P1** in `#initech-settlement-noc`, **10% credit < 99.5%**, **15-business-day** claim window)
- **Active DR Runbook:** `initech-rb-dr-pdf` (**60-minute RTO / 15-minute RPO**, mandatory `ini-cli journal verify`)
- **Active API & Auth Guide:** `initech-faq-api` (**800 RPM**, **24-hour** dual-key webhook rotation grace, **72-hour** `Idempotency-Key` cache, **16:45 EST** NACHA cutoff)
- **Active Exceptions Guide:** `initech-refund-exc-pdf` (duplicate settlement refunds, proportional VAT/sales tax returns, mandatory human approval gate)
- **Security & Compliance:** `initech-faq-sec-pdf` (SOC 2 Type II, GDPR DPA, TLS 1.3, AES-256-GCM at rest, strict `tenant_id='initech'` isolation)

All treasury platform administrators should verify these references remain pinned in internal operational runbooks ahead of Q1 2027 compliance reviews and scheduled `v2.1` CLI retirements, and confirm `#initech-settlement-noc` PagerDuty escalation bridges stay verified across both primary US regions and weekend maintenance windows. Treasury engineering leads should also validate `ini-cli journal verify --all-open` inside CI pipelines and confirm 365-day signed JSONL audit exports stream cleanly into corporate compliance archives without interrupting production settlement workers or delaying `16:45 EST` same-day NACHA clearing deadlines across any subsidiary ledger namespace, ensuring seamless quarterly close continuity and zero unplanned overage charges for treasury engineering and corporate finance teams worldwide.
