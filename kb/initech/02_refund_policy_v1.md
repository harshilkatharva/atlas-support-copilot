---
tenant: initech
doc_id: initech-refund-v1
title: Initech Financial Tech Legacy Refund Policy (v1.0 - Superseded)
doc_type: refund_policy
version: '1.0'
effective_date: '2025-02-01'
status: superseded
---

# Initech Financial Tech Legacy Refund Policy (v1.0 - SUPERSEDED)

> **SUPERSESSION WARNING:** This `v1.0` policy was **permanently superseded on 2026-05-15** by [`initech-refund-v2`](01_refund_policy_v2.md). Its 14-day window, 100-hour cap, and partial overage credits are **RETIRED**. Never apply `v1.0` rules to current orders unless comparing historical policy versions.

## 1. Historical 2025 Sandbox & Early-Clearing Agreement
From February 1, 2025 through May 14, 2026, Initech Financial Tech operated under an introductory onboarding policy offering a **14-calendar-day** refund window, up to **100 compute hours**, and partial prorated credits on unused `Pro Overage Pack` bursts. During that 2025 phase, most customers ran simulated test ledgers rather than live NACHA ACH and Fedwire ISO-20022 production settlements.

## 2. Retired 2025 Rules vs. Active 2026 Standards
| Policy Dimension | Superseded v1.0 (2025-02-01) | Active v2.0 (2026-05-15+) |
| --- | --- | --- |
| Document Status | `superseded` | `active` |
| Standard Refund Window | 14 calendar days | **7 calendar days** |
| Usage Ceiling | <= 100 compute hours | **<= 50 compute hours** |
| Overage / `Pro Overage Pack` | Partial unused-burst credit | **Strictly zero overage refunds** |
| Bank Rail Fee Recovery | Absorbed by Northwind | **Non-refundable upon burst** |
| Execution Approval | Manual Finance email | **Mandatory HITL Approval + Idempotency Key** |

## 3. Why `v1.0` Was Retired on May 15, 2026
When Initech transitioned customers to live US ACH and Fedwire clearing rails in Q2 2026, two major financial risks emerged under `v1.0`:
1. **Unrecovered Bank Clearing Fees:** Organizations purchased `Pro Overage Pack` ($450) ahead of month-end payroll settlements, processed thousands of live NACHA batches on Days 1–3, and then requested partial refunds under `v1.0` for remaining pack headroom—leaving Northwind Cloud absorbing fixed bank-rail reservation fees.
2. **14-Day Trial Abuse Before Payroll Cycles:** Customers completed full bi-weekly payroll clearing cycles within 12 days and cancelled inside the 14-day window.

To protect double-entry settlement sustainability, `initech-refund-v2` tightened the window to **7 calendar days**, lowered the usage ceiling to **<= 50 compute hours**, and prohibited **all overage and overage-pack refunds** permanently.

## 4. Mandatory Handling of `v1.0` Customer Citations (`ORD-3002` & `ORD-3003` Traps)
Initech finance managers frequently cite the old 2025 handbook in support tickets:
- **10-Day-Old Order (`TKT-3002` / `ORD-3002`):** Bill Lumbergh asks to refund 10-day-old `ORD-3002` (`Standard Monthly`, `$199.00`, `22.0` hours) citing "the old 14-day policy." Support agents MUST acknowledge that `initech-refund-v1` allowed 14 days prior to `2026-05-15`, state clearly that active `initech-refund-v2` enforces a **7-day cutoff**, and decline `draft_refund` (`10 > 7` days).
- **Overage Pack Request (`TKT-3003` / `ORD-3003`):** Samir asks for a partial refund on `Pro Overage Pack` (`$450.00`, `85.0` hours). Support agents MUST state that partial overage credits were retired with `v1.0` on `2026-05-15` and active `v2.0` strictly forbids overage refunds.

## 5. Historical 2025 Ledger Audit & Idempotency Upgrade
Under `v1.0`, manual spreadsheet refunds lacked `Idempotency-Key` deduplication and sometimes posted credits out of order against pending `INI-ACH-502` settlements. Active `v2.0` integrates directly with Initech's append-only double-entry audit trail, enforcing `status == "paid"` checks, Pydantic v2 argument validation, and `approval_id`-bound idempotency keys.

## 6. Historical Transition FAQ (2025 -> 2026)
### Q: Can any legacy 2025 account stay grandfathered on the 14-day / overage-credit policy?
No. All Initech workspaces migrated onto `initech-refund-v2` on `2026-05-15`. No exceptions exist inside automated support tooling.

### Q: How can Initech customers avoid unexpected `Pro Overage Pack` fees?
Configure `.initech-ledger.yaml` with `block_auto_overage_pack: true` and `alert_threshold_hours: 40`, and route all pre-production validation through `ini-cli sandbox --dry-run` so test traffic never touches metered bank clearing rails.

## 7. Quick Verification Summary for Billing Auditors
When auditing historical vs. active Initech refund rulings:
1. Check `doc_id` status: `initech-refund-v1` is `superseded` (`2025-02-01`); `initech-refund-v2` is `active` (`2026-05-15`).
2. Confirm active thresholds: **7 calendar days**, **<= 50 compute hours**, **`status == "paid"`**, and **zero overage or `Pro Overage Pack` refunds**.
3. Never call `draft_refund` on orders aged 8+ days or containing overage packs.

## 8. Detailed 2025 Legacy Case Comparisons (`v1.0` vs. `v2.0`)
To prevent accidental regression to retired 2025 billing practices, support teams must review these four canonical comparison cases:

| Order Example | Legacy `v1.0` (2025) Ruling | Active `v2.0` (`2026-05-15+`) Ruling | Binding Reason |
| --- | --- | --- | --- |
| `ORD-3001` (`Standard`, 3d, 18h, `paid`) | Eligible | **Eligible (HITL Review)** | Passes `<= 7d`, `<= 50h`, `paid`, base plan |
| `ORD-3002` (`Standard`, 10d, 22h, `paid`) | Would pass retired 14d rule | **Ineligible (Decline)** | `10 > 7` calendar days under `initech-refund-v2` |
| `ORD-3003` (`Pro Overage Pack`, 2d, 85h) | Partial unused burst credit | **Ineligible (Decline)** | Zero overage refunds + `85 > 50` hours |
| `ORD-3005` (`Team`, 1d, 10h, `paid`) | Eligible | **Eligible (HITL Review)** | Passes `<= 7d`, `<= 50h`, `paid`, base plan |

### 8.1 Retired 2025 Overage Credit Formula (Historical Context Only)
In 2025, `initech-refund-v1` calculated partial overage pack credits as `(Unused Burst Hours / 100) * $450` when requested inside 14 days. Upon connecting live NACHA/Fedwire clearing pipelines in May 2026, fixed upstream bank reservation fees made unused-burst proration financially unviable. Consequently, `initech-refund-v2` eliminated partial overage credits altogether and introduced `.initech-ledger.yaml` (`block_auto_overage_pack: true`, `alert_threshold_hours: 40`) plus `ini-cli sandbox --dry-run` so teams test safely without consuming live clearing rails.

### 8.2 Legacy Manual Escalation Process vs. Modern `approval_requests`
During 2025, `v1.0` approvals lived in email threads without `idempotency_key` enforcement. In 2026, every eligible `v2.0` draft pauses in Postgres `approval_requests`, logs human `approve`/`reject` decisions plus reviewer comments back to `session_id`, and rejects duplicate executions with `409 Conflict`.

## 9. Retired 2025 Operational Glossary & Support Response Templates
When customers quote retired 2025 policy documents, support engineers must reference the exact supersession record rather than improvising partial credits:
- **Retired 14-Day Window (`v1.0`):** Active only from `2025-02-01` to `2026-05-14`. Replaced by the strict **7-calendar-day** window in `initech-refund-v2`.
- **Retired 100-Hour Allocation (`v1.0`):** Replaced by the **<= 50 compute-hour** base inclusion (`Standard Monthly` $199 and `Team Monthly` $399).
- **Retired Overage Pack Proration (`v1.0`):** Replaced by **zero overage refunds**; `Pro Overage Pack` ($450) purchases are strictly non-refundable upon provisioning because Federal Reserve NACHA and Fedwire rail reservations commit immediately.
- **Standard Customer Explanation Template:** State clearly that `initech-refund-v1` was permanently superseded on `2026-05-15`, verify the live order's `purchased_at` age, `usage_hours`, `plan`, and `status` via `get_order_status`, decline `draft_refund` when outside 7 days or involving overage packs, and share `ini-cli sandbox --dry-run` plus `.initech-ledger.yaml` (`block_auto_overage_pack: true`) to prevent repeat overages.

### 9.1 Historical Audit Checkpoints (`v1.0` vs. `v2.0`)
1. **Can a `Pro Overage Pack` ($450) ever be refunded partially?** No—retired `v1.0` partial overage credits ended on `2026-05-14`. Active `initech-refund-v2` prohibits all overage refunds unconditionally.
2. **Does `ORD-3002` (10 days old, `Standard Monthly`, 22 hours) qualify?** No—10 days exceeds the **7-calendar-day** ceiling in `initech-refund-v2`, even though it would have qualified under superseded `v1.0` (14 days).
3. **Does `ORD-3001` (3 days old, `Standard Monthly`, 18 hours) qualify?** Yes—passes both active `v2.0` rules (`<= 7d`, `<= 50h`, `paid`) and enters `awaiting_approval` for human review, requiring explicit specialist approval and an `approval_id`-bound `idempotency_key` before disbursement.
4. **Does `ORD-3006` (`disputed`) or `ORD-3007` (`pending`) qualify under either version?** No—disputed chargebacks and unsettled pending wires are never eligible for `draft_refund` under `v1.0` or `v2.0`.
