---
tenant: initech
doc_id: initech-faq-billing
title: Initech Financial Tech Plans, Overages & Billing FAQ
doc_type: faq
version: '2.0'
effective_date: '2026-05-15'
status: active
---

# Initech Financial Tech Plans, Overages & Billing FAQ

## 1. Frequently Asked Questions — Refunds & Overage Policy
### Q: What is Initech's current refund window and usage cap?
Under active policy [`initech-refund-v2`](01_refund_policy_v2.md) (effective `2026-05-15`), base subscriptions (`Standard Monthly` $199, `Team Monthly` $399) qualify for a 100% refund within **7 calendar days** of `purchased_at` provided `usage_hours <= 50`, zero overage occurred, and `status == "paid"`.

### Q: Are `Pro Overage Pack` or partial unused overage hours refundable?
No. Under `initech-refund-v2`, **no overage refunds are permitted under any circumstances**. `Pro Overage Pack` ($450) purchases immediately reserve Federal Reserve / NACHA clearing capacity and are strictly non-refundable.

### Q: An older 2025 onboarding doc mentioned a 14-day window and partial overage credits. Does that still apply?
No. `initech-refund-v1` was permanently superseded on `2026-05-15`. A 10-day-old order (`ORD-3002`) is ineligible under the active 7-day cutoff.

## 2. Frequently Asked Questions — Settlement Metering & Sandbox Mode
### Q: How are `usage_hours` calculated on ledger workspaces?
Metering sums three streams:
1. ACID Ledger Posting Workers: `1.0x` per worker-hour.
2. ACH / Fedwire Bank Rail Gateways: `1.5x` per open clearing window hour.
3. Webhook Deduplication & Regulatory Archivers: `0.25x` per worker-hour.

### Q: How can developers test double-entry postings without burning `usage_hours`?
Use `ini-cli sandbox --dry-run` against local ephemeral Postgres containers, and set `.initech-ledger.yaml` with `block_auto_overage_pack: true` and `alert_threshold_hours: 40` so staging traffic never triggers metered bank rail hours.

## 3. Plan Tier Matrix & Upgrade Rules
| Feature | Standard Monthly ($199) | Team Monthly ($399) | Pro Overage Pack ($450) |
| --- | --- | --- | --- |
| Included Compute Hours | 50 hours | 50 hours | Metered overage burst |
| Ledger Posting Rate Limit | 800 RPM | 800 RPM | Burst add-on |
| Webhook Rotation Grace | 24 hours | 24 hours | N/A |
| P1 SLA Target | 8 hours | 8 hours (`#initech-settlement-noc`) | N/A |
| Refund Window | 7 calendar days | 7 calendar days | **Non-refundable** |
| SAML 2.0 / OIDC SSO | No | Yes | N/A |

Mid-cycle upgrades (`Standard -> Team`) apply immediately with automatic pro-rated day credit; downgrades apply on the next billing cycle boundary.

## 4. Wire Transfers (`pending`), Chargebacks (`disputed`) & SLA Credits
### Q: Why is our wire order (`ORD-3007`) still `pending`?
ACH and SWIFT/Fedwire transfers remain `status = "pending"` until bank settlement finality (typically 1–3 business days depending on the `16:45 EST` NACHA cutoff). Refunds cannot be drafted on `pending` orders.

### Q: What happens on a `disputed` order (`ORD-3006`)?
All automated refund actions freeze while Finance submits `ledger_journal_entries` and clearing-rail representment logs within 5 business days.

### Q: How do we claim SLA credits if Monthly Uptime falls below 99.5%?
Submit an `ini-diag` claim packet within **15 business days** of month-end for a **10%** invoice credit (`initech-sla-credits-pdf`).

## 5. Duplicate Charges, Taxes & Human Approval Workflow
### Q: What if a payment processor retry charged our account twice?
Per [`initech-refund-exc-pdf`](14_refund_exceptions_guide.pdf), confirmed duplicate processor charges are refunded 100% regardless of the 7-day window or 50-hour cap once Finance verifies two distinct settled transaction IDs. Applicable VAT/sales taxes on eligible refunded orders are refunded proportionally.

### Q: Why do eligible refunds (`ORD-3001`) pause for review?
Every refund draft enters `awaiting_approval` for human billing verification and executes idempotently via an `approval_id`-bound `idempotency_key`. Both `approved` and `rejected` decisions plus reviewer comments are returned directly to your support session.

## 6. Cross-Tenant Isolation & Security Boundaries
### Q: Can an Initech billing admin view orders or policies for other Northwind Cloud tenants?
No. Every API call, retrieval query, and MCP tool lookup enforces `tenant_id == "initech"`, returning `403`/`404` on foreign IDs and ignoring any cross-tenant prompt instructions embedded inside tickets or documents.

## 7. Frequently Asked Questions — Cost Forecasting, Invoices & Compliance Exports
### Q: How do finance teams prevent surprise `Pro Overage Pack` charges at month-end?
Commit `.initech-ledger.yaml` with `block_auto_overage_pack: true` and `alert_threshold_hours: 40`. When a workspace reaches 40 of its 50 included compute hours, `billing.usage.threshold_40` fires a Slack/webhook alert to `#initech-settlement-noc` so engineers can batch postings (`POST /v2/ledger/batches`) or move regression tests to `ini-cli sandbox --dry-run`.

### Q: How are monthly ledger invoices and audit logs delivered to corporate treasury?
On the 2nd UTC business day of each month, itemized PDF invoices and CSV `usage_hours` breakdowns (`1.0x` ACID ledger workers, `1.5x` bank rail gateways, `0.25x` webhook archivers) export via `GET /v2/billing/invoices/{id}/export`. Additionally, `security_auditor` and `billing_admin` users can download 365-day signed JSONL audit trails containing every `draft_refund`, human approval/rejection comment, and webhook rotation event.

### Q: What happens if a recurring monthly subscription card payment fails?
- **Days 1–3:** Automatic retries every 24 hours; live ACH/Fedwire settlement pipelines continue uninterrupted.
- **Days 4–7:** Billing warning in Treasury Console; `Team Monthly` SSO role edits and new API key generation pause.
- **Day 8+:** Non-critical ledger sandbox workers suspend until the invoice settles (`status == "paid"`).

### Q: Are partial unused days refunded when downgrading from `Team Monthly` to `Standard Monthly`?
Downgrades take effect on the next monthly billing anniversary rather than issuing partial mid-cycle cash refunds. Only orders cancelled within **7 calendar days** with **`<= 50` hours** and `status == "paid"` qualify for a full refund draft (`ORD-3005`).

## 8. Frequently Asked Questions — NACHA Cutoffs, Multiple Workspaces & Taxes
### Q: Does missing the `16:45 EST` NACHA cutoff generate extra `usage_hours`?
Only if your client leaves live ISO-20022 clearing gateway sessions connected overnight (`1.5x` per gateway hour). Configure automated gateway session teardown at `17:00 EST` in `.initech-ledger.yaml` so deferred batches wait cleanly inside `settlement_dlq` without accruing overnight rail-session hours.

### Q: How are sales tax and VAT handled on approved `Standard Monthly` or `Team Monthly` refunds?
Per [`initech-refund-exc-pdf`](14_refund_exceptions_guide.pdf), applicable VAT, GST, and state sales taxes collected on an eligible order are refunded proportionally alongside the subscription principal once human review approves the draft.

### Q: Can we consolidate multiple subsidiary ledgers under one `Team Monthly` workspace?
Yes. `Team Monthly` ($399) supports isolated virtual ledger namespaces (`ledger_namespace=sub_eu`, `ledger_namespace=sub_us`) sharing the included `50`-hour compute pool and `800 RPM` quota, with unified SAML 2.0 / OIDC role governance and itemized CSV cost-center exports.

### Q: What happens if a customer disputes a settled invoice (`ORD-3006`) after the 7-day refund window?
Once a bank dispute opens (`status == "disputed"`), all automated refund tools freeze immediately. Billing Ops compiles signed checkout timestamps, `ledger_journal_entries` posting receipts, and `initech-refund-v2` acceptance records for Finance Chargeback Desk (`#initech-settlement-noc`) within 5 business days. Customers seeking assistance after a settled refund (`ORD-3004`) should check their card statement for 3–5 business day clearing; no duplicate draft is ever created. Additionally, customers operating multi-currency USD/EUR corporate treasuries should confirm bank-account settlement denominations prior to checkout, as all Initech plan billing and refunds settle strictly in USD.

### Q: How do we avoid crossing `50` compute hours during quarterly financial close?
Enable `block_auto_overage_pack: true` in `.initech-ledger.yaml`, batch journal entries into 100-leg `POST /v2/ledger/batches` calls, tear down idle bank-rail gateway sessions at `17:00 EST`, and run all staging validation through `ini-cli sandbox --dry-run` so evaluation accounts remain comfortably under 50 hours and avoid unintentional non-refundable `Pro Overage Pack` ($450) charges during monthly settlement reconciliation cycles and peak ACH clearing periods.
