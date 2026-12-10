---
tenant: acme
doc_id: acme-faq-billing
title: Acme Robotics Corp Fleet Plans, Metering & Billing FAQ
doc_type: faq
version: '2.0'
effective_date: '2026-06-01'
status: active
---

# Acme Robotics Corp Fleet Plans, Metering & Billing FAQ

## 1. Frequently Asked Questions — Refunds & Cancellations
### Q: What is Acme Robotics Corp's active refund window and usage ceiling?
Under active policy [`acme-refund-v2`](01_refund_policy_v2.md) (effective `2026-06-01`), eligible `Starter Monthly`, `Pro Monthly`, and `Business Monthly` orders qualify for a 100% refund within **14 calendar days** of `purchased_at`, provided `usage_hours <= 100` and `status == "paid"`.

### Q: An older onboarding PDF mentioned a 30-day window and 200 hours. Can we still use that?
No. That pilot policy (`acme-refund-v1`) was permanently superseded on `2026-06-01`. Orders older than 14 days (such as 20 days old) are ineligible under active `acme-refund-v2`.

### Q: How does human review work when a refund is eligible?
When your order qualifies (e.g., `ORD-1042` at 5 days and 28 hours), the support copilot validates eligibility and submits a refund draft that pauses in `awaiting_approval` for a billing specialist. Once approved, funds return to the original card or bank account within 3–5 business days.

### Q: Can we refund an `Enterprise Annual Addon` within 14 days?
No. `Enterprise Annual Addon` ($4,500.00) allocates dedicated regional MQTT shards and private cellular SIM pools, which are non-refundable once provisioned.

## 2. Frequently Asked Questions — Telemetry & Simulation Metering
### Q: Why did `usage_hours` increase while our robots were parked overnight?
Every AMR keeping an active mTLS session open to `mqtt.acme.northwind.cloud:8883` accrues `0.05` compute hours per wall-clock hour unless placed into `maintenance_sleep` via `acme-edge-ctl sleep`. For a 25-robot fleet parked for 72 hours over a holiday weekend, idle heartbeats consume `25 * 72 * 0.05 = 90.0` compute hours.

### Q: How are cloud Gazebo/Isaac simulation jobs metered?
Each simulation worker pod bills at `1.0` compute hour per vCPU-pod hour. Running 10 parallel navigation replay pods for 12 hours consumes `120.0` compute hours, which exceeds the `100`-hour refund cap.

### Q: How are MCAP sensor bag uploads metered?
Raw `/camera/rgb`, `/velodyne_points`, and `/imu/data` uploads trigger cloud indexing workers billed at `0.5` compute hours per GB indexed. Compressing point clouds locally with Zstandard before upload reduces both WAN bandwidth and indexing hours by ~40%.

### Q: How can we enforce an automatic safety cutoff below 100 hours?
Add the following guardrail block to `.acme-sim.yaml` in your robotics workspace:
```yaml
simulation:
  max_wall_clock_minutes: 90
  auto_shutdown_idle_minutes: 10
  alert_threshold_hours: 80
  notify_channel: "#acme-oncall-ops"
```

## 3. Plan Tier Matrix, Quotas & Prorated Upgrades
| Feature | Starter Monthly ($99) | Pro Monthly ($299) | Business Monthly ($799) |
| --- | --- | --- | --- |
| Connected AMRs | Up to 5 | Up to 25 | Up to 150 |
| Telemetry API RPM | 600 RPM | 1,200 RPM | 2,400 RPM |
| MCAP Sensor Bag Retention | 7 days | 30 days | 180 days |
| Fast DDS Cloud Relay | Shared | Dedicated | Multi-Region HA |
| SAML 2.0 / OIDC SSO | No | No | Yes |
| Webhook Dual-Key Rotation | 72h grace | 72h grace | 72h grace |
| P1 SLA Target | 4 hours | 4 hours | 4 hours |

### Q: How do mid-cycle upgrades and downgrades work?
Upgrades (`Starter -> Pro` or `Pro -> Business`) take effect immediately and issue an automatic pro-rated credit for unused days on the prior tier. Downgrades take effect on the next UTC monthly anniversary date.

## 4. Payment Methods, Failed Charges & Tax Handling
### Q: What payment methods does Northwind Cloud accept for Acme workspaces?
Corporate credit/debit cards, US ACH direct debit, and SEPA/SWIFT wire transfers (available on `Business Monthly` and `Enterprise Annual Addon`). Note that wire/ACH orders remain `status = "pending"` until clearing-house settlement completes.

### Q: What happens if a monthly card renewal fails?
- **Days 1–3:** Automated smart retries every 24 hours with zero disruption to live robot telemetry.
- **Days 4–7:** Billing alert displayed in Fleet Console; new RAUC OTA firmware deployments are temporarily held.
- **Day 8+:** Cloud simulation workers and MCAP indexing pause until the overdue invoice settles.

### Q: Are VAT/GST taxes refunded when a refund is approved?
Yes. Per [`acme-refund-exc-pdf`](14_refund_exceptions_guide.pdf), applicable taxes collected on the order are refunded proportionally alongside the principal amount.

## 5. Duplicate Charges, Disputes & Invoice Troubleshooting
### Q: What happens if a payment gateway retry charged our corporate card twice?
Per [`acme-refund-exc-pdf`](14_refund_exceptions_guide.pdf), confirmed duplicate processor charges for the same billing cycle are eligible for a 100% refund of the duplicate transaction regardless of `usage_hours` or the 14-day window. Open a billing ticket with both transaction IDs.

### Q: Can we request a refund while a bank chargeback is open?
No. Orders in `status = "disputed"` are frozen under Visa/Mastercard representment rules until the issuing bank resolves the dispute. Contact `#acme-oncall-ops` to coordinate with our Finance Chargeback Desk.

### Q: Where do we submit SLA credit claims if uptime falls below 99.9%?
Your `billing_admin` must submit an SLA credit claim ticket within **15 business days** after month-end attaching `acme-edge-ctl diag --since <UTC>` logs as detailed in [`acme-sla-credits-pdf`](11_sla_credit_schedule.pdf).

## 6. Fleet Sizing, Cost Forecasting & Invoice Exports
### Q: How do I estimate monthly `usage_hours` before onboarding a new warehouse?
Use the three-part sizing checklist before deploying AMRs into production:
1. Count active simulation engineers (`N_sim`) and multiply expected weekly Gazebo runs by container concurrency (`8` pods * `4` hours/week * `4` weeks = `128` compute hours/month).
2. Measure weekly MCAP bag upload volume in GB and multiply by `0.5` compute hours/GB.
3. Multiply connected robots by non-sleep wall-clock hours times `0.05` (enabling `acme-edge-ctl sleep` for 8 hours nightly cuts idle heartbeat consumption by 33%).

### Q: Can Finance teams receive itemized CSV and PDF invoices per warehouse site?
Yes. Workspace `billing_admin` users can tag each fleet cluster with a `cost_center` label (for example, `cost_center=warehouse-ohio-02`). Monthly PDF invoices and machine-readable CSV usage breakdowns export automatically on the 2nd UTC day of each month via `GET /v2/billing/invoices/{id}/export` or through the Fleet Console Billing tab.

### Q: What happens if our fleet temporarily exceeds 25 AMRs on `Pro Monthly`?
Workspaces include a 48-hour soft burst allowance of up to 5 extra AMRs (`30` total) so warehouse pilots do not drop telemetry mid-shift. If expansion persists beyond 48 hours, the Fleet Console prompts an upgrade to `Business Monthly` (`150` AMRs, `2,400 RPM`) with automatic pro-rated day credit.

## 7. Multi-Site Organizations, Cost Centers & Annual Renewal Notice
### Q: Can we consolidate multiple warehouse sites under one Acme workspace?
Yes. Organizations running 3 or more warehouses should subscribe to `Business Monthly` ($799, up to 150 AMRs) or pair `Business Monthly` with an `Enterprise Annual Addon` ($4,500) for unlimited AMRs, private APN SIM pooling, and multi-region HA Fast DDS relays. Remember that `Enterprise Annual Addon` orders are non-refundable once provisioned, and annual contracts auto-renew unless cancelled at least 15 days prior to the annual renewal timestamp.

### Q: How are `pending` ACH/wire orders handled in billing support?
Wire transfers and ACH direct debits typically take 2–4 business days to clear. While `status == "pending"`, telemetry seats remain in trial grace mode, and no refund draft can be initiated against unsettled funds. Once clearing completes, the order transitions to `status == "paid"` and the 14-calendar-day eligibility window is measured from `purchased_at`.
