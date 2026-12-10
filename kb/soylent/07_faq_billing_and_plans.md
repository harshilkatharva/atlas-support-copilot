---
tenant: soylent
doc_id: soylent-faq-billing
title: Soylent Data Labs Plans, Tiered Refund Fees & Storage Billing FAQ
doc_type: faq
version: '2.0'
effective_date: '2026-09-01'
status: active
---

# Soylent Data Labs Plans, Tiered Refund Fees & Storage Billing FAQ

## 1. Frequently Asked Questions — Tiered Refunds & Usage Caps
### Q: How does Soylent's tiered 14-day refund policy work?
Under active policy [`soylent-refund-v2`](01_refund_policy_v2.md) (effective `2026-09-01`), paid orders with `usage_hours <= 120` qualify for:
- **Days 0–7 after purchase:** **100% full refund** (`0%` administrative fee, e.g., `$350.00` on `ORD-4001`).
- **Days 8–14 after purchase:** **90% refund** (**10% administrative fee deducted**, e.g., `$450.00` on `$500.00` order `ORD-4002`).
- **Day 15+:** No standard refund (`ORD-4005`).

### Q: An older 2025 FAQ mentioned zero admin fees for all 14 days and a 150-hour cap. Does that apply?
No. `soylent-refund-v1` was superseded on `2026-09-01`. Orders with `140` usage hours (`ORD-4003`) exceed the active `120`-hour ceiling and are ineligible.

## 2. Frequently Asked Questions — Pipeline & Storage Metering
### Q: What counts toward the 120-hour usage cap?
1. Nextflow alignment/variant-calling container hours (`1.0x` per container-hour).
2. NVMe `/scratch` usage exceeding the `5 TB` free allowance (`0.2x` per TB-hour).
3. Expedited (`1–5m`) Glacier FASTQ restorations (`0.5x` per TB restored).

### Q: Why did our `Lab Scale` run consume 140 hours in 4 days?
Scattering `GATK` across 35 parallel vCPU containers for 4 hours consumes `140` container-hours. Enable `cleanup = true` in `nextflow.config` and monitor `billing.usage.threshold_100` webhooks to avoid crossing `120` hours.

## 3. Plan Tier Matrix & Upgrade Rules
| Feature | Lab Starter ($120) | Lab Pro ($350–$500) | Lab Scale ($950) |
| --- | --- | --- | --- |
| Compute Workers | 4x vCPU FastQC | 32x vCPU BWA/STAR | 128x vCPU GATK |
| Free NVMe `/scratch` | 1 TB | 5 TB | 20 TB |
| Ingestion API RPM | 600 RPM | 1,800 RPM | 3,600 RPM |
| Webhook Dual-Key Grace | 96 hours | 96 hours | 96 hours |
| P1 SLA Target | 4 hours | 2 hours | 2 hours (`#soylent-pipeline-sre`) |
| SAML 2.0 / OIDC SSO | No | Yes | Yes + SCIM |

## 4. Payments, Glacier Rehydration Fees & SLA Credits
### Q: Are Expedited Glacier restore charges refundable?
No—pass-through object-store restoration fees (`SOY-GLACIER-403` Expedited tier) are excluded. Use `Standard` (`3–5h`) or `Bulk` (`5–12h`) restoration whenever schedules permit.

### Q: How do we claim SLA credits if Monthly Uptime drops below 99.9%?
Submit a `soy-diag` claim ticket within **10 business days** of month-end (`10%` credit for `99.0%–99.89%`, `25%` credit below `99.0%`). See [`soylent-sla-credits-pdf`](11_sla_credit_schedule.pdf).

## 5. Duplicate Charges, Pending ACH & Cross-Tenant Isolation
### Q: What if a gateway retry billed our card twice (`soylent-refund-exc-pdf`)?
Duplicate processor settlements refund **100%** with zero administrative fee regardless of Days 8–14 or `usage_hours` once Finance confirms two transaction IDs.

### Q: Why is `ORD-4007` still `pending`?
ACH transfers take 1–3 banking days to clear (`TKT-4007`); refunds cannot be drafted until `status == "paid"`.

## 6. Frequently Asked Questions — Human Review, Cost Forecasting & Invoices
### Q: Why did my eligible refund request (`ORD-4001` or `ORD-4002`) pause instead of settling immediately?
Every state-changing `draft_refund` request pauses at a mandatory human-in-the-loop review checkpoint (`status: "awaiting_approval"`). Once a human billing reviewer approves or rejects the request, both the decision (`approved` or `rejected`) and the reviewer's written explanation return directly to your session, and approved refunds settle to your payment method within 3–5 business days.

### Q: How do lab managers forecast `usage_hours` before running large cohorts?
Calculate monthly compute consumption using three factors:
1. Multiply parallel alignment/variant containers by expected wall-clock hours (`1.0x`). For example, 16 `BWA-MEM2` containers running 6 hours = `96.0` hours.
2. Keep ephemeral Nextflow `-work-dir` files under your included NVMe `/scratch` baseline (`1 TB` Starter, `5 TB` Pro, `20 TB` Scale) with `cleanup = true` so `0.2x` TB-hour over-retention never accumulates.
3. Rehydrate Glacier FASTQ datasets via `--tier Standard` (`3–5h`) or `--tier Bulk` (`5–12h`) instead of Expedited (`1–5m`, `0.5x`/TB).

### Q: How are VAT/GST taxes calculated on a Day 8–14 tiered refund?
Per [`soylent-refund-exc-pdf`](14_refund_exceptions_guide.pdf), taxes are refunded proportionally with the eligible principal (`100%` on Days 0–7; `90%` on Days 8–14). For example, if a `$500.00` order collected `$50.00` VAT (`$550.00` total) and is refunded on Day 10 (`90%`), `$450.00` principal plus `$45.00` VAT are returned.

### Q: What happens if a monthly subscription card payment fails?
- **Days 1–3:** Automated smart retries every 24 hours; live sequencing pipelines and sample-registry reads continue normally.
- **Days 4–7:** Billing notice banner in Lab Console; new `Lab Scale` cohort bursts are held.
- **Day 8+:** Non-critical Nextflow workers pause and NVMe `/scratch` transitions to read-only until payment settles (`status == "paid"`).

### Q: Can Soylent lab admins inspect orders or policies from other tenants?
No. Strict tenant isolation enforces `X-Tenant-ID == "soylent"` across all KB queries, ticket lookups, order lookups, and refund drafts, returning `403`/`404` on foreign tenant IDs.

## 7. Frequently Asked Questions — Cold Storage Lifecycle, Cohorts & Compliance
### Q: Which Glacier restoration tier should research teams pick to minimize extra billing?
Select `--tier Standard` (`3–5 hours`) or `--tier Bulk` (`5–12 hours`) via `soylent-cli storage rehydrate` whenever possible. Reserve `--tier Expedited` (`1–5 minutes`) for urgent clinical reruns because Expedited restoration bills `0.5` compute hours per TB against your `120`-hour refund cap and incurs non-refundable pass-through egress charges.

### Q: How do we compare `Lab Starter`, `Lab Pro`, and `Lab Scale` refund math?
All three tiers share the identical `soylent-refund-v2` gates (`<= 14` calendar days, `<= 120` pipeline hours, `status == "paid"`):
- `Lab Starter` (`$120.00`): `$120.00` refund on Days 0–7; `$108.00` (`90%`) on Days 8–14.
- `Lab Pro` (`$350.00` or `$500.00`): `$350.00` / `$500.00` on Days 0–7; `$315.00` / `$450.00` (`90%`) on Days 8–14.
- `Lab Scale` (`$950.00`): `$950.00` on Days 0–7; `$855.00` (`90%`) on Days 8–14.

### Q: Can multiple sequencing labs share one `Lab Scale` workspace with separate cost centers?
Yes. Tag each Nextflow run with `params.cost_center = "lab-cohort-b"` in `nextflow.config`. Monthly PDF invoices and CSV `usage_hours` exports (`GET /v2/billing/invoices/{id}/export`) break down alignment hours, NVMe `/scratch` over-retention, and Glacier restore fees per `cost_center`, while `security_auditor` roles can export 365-day signed JSONL audit trails.

### Q: Are partial-usage refunds offered if our lab used 50 of 120 hours on Day 16?
No. Day 15 and beyond (`21`-day `ORD-4005`) are ineligible for refunds under `soylent-refund-v2`. Only orders inside the **14-calendar-day** window with `usage_hours <= 120` and `status == "paid"` qualify (`100%` on Days 0–7, `90%` / `10%` admin fee on Days 8–14).

### Q: How do we avoid hitting the 120-hour cap on multi-sample `nf-core/rnaseq` runs?
Stage inputs into `/scratch/nvme` using `Standard` Glacier restore ahead of launch, set `cleanup = true` and `maxErrors = 2` in `nextflow.config`, monitor `billing.usage.threshold_100` alerts, and test small 2-sample subsets on `Lab Starter` ($120) before scaling to `Lab Scale` ($950). Keeping intermediate `-work-dir` footprints under `5 TB` prevents unexpected `0.2x` TB-hour over-retention charges during multi-day cohort alignments and helps research workspaces stay well below the `120`-hour refund cap (`soylent-refund-v2`) across `Lab Starter`, `Lab Pro`, and `Lab Scale` subscriptions. For multi-region cohorts, verify cost-center tags (`params.cost_center`) are set prior to launch so monthly billing exports allocate compute cleanly across research groups and grant budgets, preventing surprise over-limit rejections during refund eligibility reviews and keeping multi-sample Nextflow budgets predictable across every billing cycle.
