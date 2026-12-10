---
tenant: globex
doc_id: globex-faq-billing
title: Globex Enterprise Systems GPU Quotas, Plans & Billing FAQ
doc_type: faq
version: '2.0'
effective_date: '2026-08-01'
status: active
---

# Globex Enterprise Systems GPU Quotas, Plans & Billing FAQ

## 1. Frequently Asked Questions — Refunds & Cancellations
### Q: What is Globex's active refund window and GPU usage cap?
Under active policy [`globex-refund-v2`](01_refund_policy_v2.md) (effective `2026-08-01`), eligible `Starter Monthly`, `Pro Monthly`, `Growth Monthly`, and `Enterprise Monthly` orders qualify for a 100% refund within **30 calendar days** of `purchased_at`, provided `usage_hours <= 250` and `status == "paid"`.

### Q: An older 2025 contract sheet mentioned a 45-day window and 400 hours. Does that apply?
No. `globex-refund-v1` was permanently superseded on `2026-08-01`. A 40-day-old order (`ORD-2002`) is ineligible under the active 30-day window.

### Q: What is the cancellation notice period for dedicated GPU cluster reservations?
Dedicated bare-metal InfiniBand GPU block reservations require **15 calendar days** advance cancellation notice prior to the next renewal boundary.

### Q: What if our training job hit 310 GPU hours within 6 days of purchase?
Orders exceeding `250.0` GPU compute hours (e.g., `ORD-2003`) are ineligible for refunds under `globex-refund-v2`. Always configure `activeDeadlineSeconds` on `PyTorchJob` specs to prevent runaway cluster usage.

## 2. Frequently Asked Questions — GPU & Lustre Metering
### Q: How does a 1-day training run burn 250+ `usage_hours`?
Globex meters **per-GPU wall-clock hours**: an 8-GPU `Growth Monthly` H100 node running for 32 hours consumes `8 * 32 = 256` GPU hours. Preemptible spot H100 nodes meter at `0.5x` (`128` GPU hours for the same wall-clock duration).

### Q: Are Lustre checkpoint volumes metered toward `usage_hours`?
Every workspace includes `10 TB` of Lustre NVMe scratch free. Storage above `10 TB` accrues `0.1` compute hours per TB-hour until checkpoints are pruned or archived to object storage.

### Q: Do stalled jobs waiting on `GLX-NCCL-003` still consume GPU hours?
Yes—pods holding scheduled GPUs meter `usage_hours` until terminated. Set `TORCH_NCCL_BLOCKING_WAIT=1` and `activeDeadlineSeconds` so stalled collectives exit cleanly instead of idling overnight.

## 3. Plan Tier Matrix & Upgrade Rules
| Feature | Starter ($149) | Pro ($499) | Growth ($1,200) | Enterprise ($2,400) |
| --- | --- | --- | --- | --- |
| Max GPUs Included | 1x L40S | 4x H100 Spot | 8x H100 IB | 32x H100 IB + TAM |
| Control-Plane API RPM | 1,000 RPM | 2,000 RPM | 3,000 RPM | 6,000 RPM |
| Free Lustre Scratch | 2 TB | 5 TB | 10 TB | 50 TB |
| Webhook Dual-Key Grace | 48 hours | 48 hours | 48 hours | 48 hours |
| P1 SLA Target | 4 hours | 2 hours | 1 hour | 1 hour (`#globex-tam-bridge`) |
| SAML 2.0 / OIDC SSO | No | Yes | Yes | Yes + SCIM |

Upgrades take effect immediately with automatic pro-rated day credit; downgrades apply on the next monthly anniversary.

## 4. Payments, Disputes & SLA Service Credits
### Q: What happens when a bank chargeback puts an order in `disputed` status?
Automated refunds freeze immediately and Finance Assemble Representment logs via `#globex-tam-bridge`.

### Q: How do we claim SLA credits when Monthly Uptime drops below 99.95%?
Submit a claim ticket with `glx-diag` logs within **30 calendar days** after month-end (`15%` credit for `99.50%–99.94%`, `30%` credit below `99.50%`). See [`globex-sla-credits-pdf`](11_sla_credit_schedule.pdf).

## 5. Spot Preemption, Multi-Node Sizing & Cost Forecasting
### Q: How do preemptible H100 nodes on `Pro Monthly` affect `usage_hours` and SLAs?
Preemptible Spot H100 allocations burn `usage_hours` at **0.5x** per GPU-hour, allowing teams to stretch their **250-hour** evaluation window twice as far when running fault-tolerant checkpointed training (`save_every_n_steps=200`). However, intentional spot capacity evictions do not count as SLA downtime under `globex-sla-v2`.

### Q: How do we prevent Lustre scratch bloat from quietly burning `usage_hours`?
Configure automated S3 archival lifecycle rules in `/mnt/lustre-ckpt/.glx-tiering.yaml`:
```yaml
lustre_tiering:
  workspace_free_tb: 10
  archive_checkpoints_older_than_hours: 24
  keep_latest_n_checkpoints: 3
  alert_at_tb: 8.5
```
Archiving older intermediate optimizer states keeps workspace usage under the `10 TB` free allowance and prevents `0.1x` TB-hour over-retention metering.

### Q: What happens if a monthly card or ACH renewal payment fails?
- **Days 1–3:** Automatic payment retries every 24 hours; running `PyTorchJob` pods continue uninterrupted.
- **Days 4–7:** Warning banner in the Cluster Console; new 32-GPU bare-metal reservations are paused.
- **Day 8+:** Non-critical training queues pause and Lustre scratch switches to read-only until the invoice returns to `status == "paid"`.

## 6. Duplicate Gateway Retries, Taxes & Cross-Tenant Rules
### Q: What if a billing retry double-charged our corporate card?
Per [`globex-refund-exc-pdf`](14_refund_exceptions_guide.pdf), confirmed duplicate processor charges for the same monthly cycle are refunded 100% regardless of `usage_hours` or the 30-day window. Applicable VAT/GST/sales taxes on eligible refunds are returned proportionally.

### Q: Can a Globex admin look up or refund an order from another Northwind Cloud tenant?
No. Strict tenant isolation enforces `X-Tenant-ID == "globex"` across all KB retrieval, ticket lookups, order lookups, and refund drafts. Foreign order IDs return `403`/`404`.

## 7. Frequently Asked Questions — Human Approval, Budgets & Invoices
### Q: Why did my eligible refund request (`ORD-2001`) pause instead of crediting immediately?
Every state-changing refund draft in Northwind Cloud pauses at a mandatory human-in-the-loop review checkpoint (`status: "awaiting_approval"`). Once a human billing reviewer approves or rejects the request, both the decision (`approved` or `rejected`) and the reviewer's written explanation are posted back to your session, and approved refunds settle to the original payment method within 3–5 business days.

### Q: How can FinOps teams track GPU burn per `PyTorchJob` label?
Tag every `PyTorchJob` manifest with `globex.io/cost-center` and `globex.io/experiment`. On the 2nd UTC day of each month, `GET /v2/billing/invoices/{id}/export` emits itemized CSV and PDF reports breaking down `1.0x` on-demand H100 hours, `0.5x` spot H100 hours, and `0.1x` Lustre `> 10 TB` scratch charges per label.

### Q: Does Globex allow partial-usage refunds on `Growth Monthly`?
No. Under `globex-refund-v2`, orders meeting all four criteria (`<= 30` calendar days, `<= 250` GPU hours, `status == "paid"`, eligible tier) qualify for a full 100% refund draft; orders exceeding `250` GPU hours or `30` days are ineligible for standard refunds.

### Q: How do we avoid accidentally exceeding 250 hours during onboarding tests?
Enable `activeDeadlineSeconds: 43200` on `PyTorchJob` specs, configure `billing.usage.threshold_200` alert webhooks, and prune intermediate `/mnt/lustre-ckpt` files older than 24 hours with `.glx-tiering.yaml`. Additionally, always start distributed training validation on 1–2 GPUs (`Starter` or `Pro Spot` at `0.5x` burn) before scaling to full 8-GPU or 32-GPU InfiniBand slices, and configure `TORCH_NCCL_BLOCKING_WAIT=1` so stalled DataLoaders terminate within 10 minutes instead of burning 8x GPU hours overnight.

### Q: What happens when a monthly invoice enters `status == "pending"` (`ORD-2007`)?
ACH direct debits and international SWIFT wires typically clear within 2–4 business days. While an order remains `pending`, GPU quota operates in provisional grace mode and `draft_refund` cannot process against unsettled funds. Once clearing settles, `status` transitions to `paid` and the 30-day window runs from `purchased_at`.

### Q: How do we request a multi-node GPU quota increase above 32x H100?
Submit a capacity planning ticket tagging `#globex-tam-bridge` at least 10 business days before launch so Fabric Engineering can verify InfiniBand leaf-spine headroom and Lustre OST striping throughput. Temporary burst requests up to 64x H100 require explicit TAM approval and follow standard per-GPU `usage_hours` metering (`1.0x` on-demand, `0.5x` spot) under `globex-refund-v2`, with mandatory `15-day` advance cancellation notice for dedicated bare-metal InfiniBand cluster allocations across all enterprise workspaces.
