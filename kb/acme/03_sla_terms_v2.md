---
tenant: acme
doc_id: acme-sla-v2
title: Acme Robotics Corp Service Level Agreement (v2.0)
doc_type: sla_terms
version: '2.0'
effective_date: '2026-06-01'
status: active
supersedes: acme-sla-v1
---

# Acme Robotics Corp Service Level Agreement (v2.0)

## 1. Agreement Scope & Supersession of `v1.0`
This Service Level Agreement (`acme-sla-v2`) establishes the binding availability commitments, incident severity classifications, response time targets, and service credit remedies for **Acme Robotics Corp** (`acme`) production deployments on Northwind Cloud. Effective **2026-06-01**, `acme-sla-v2` permanently supersedes [`acme-sla-v1`](04_sla_terms_v1.md), raising monthly uptime guarantees from `99.5%` to **`99.9%`** and reducing P1 critical incident response from `8 hours` to **`4 hours`**.

## 2. Covered Services & Monthly Uptime Percentage (`99.9%`)
Northwind Cloud guarantees a **99.9% Monthly Uptime Percentage** across Acme's three production control-plane services:
1. **Managed EMQX mTLS Telemetry Brokers** (`mqtt.acme.northwind.cloud:8883`)
2. **Managed Fast DDS Cloud Discovery Relays** (`dds.acme.northwind.cloud:11811`)
3. **RAUC OTA Firmware Registry & Fleet Management REST API** (`/v2/fleet/*`, `/v2/ota/*`)

**Uptime Calculation Formula:**
`Monthly Uptime % = ((Total Minutes in Calendar Month - Verified Downtime Minutes) / Total Minutes in Calendar Month) * 100`

### 2.1 Synthetic Probe & Broker Availability Methodology
Availability is evaluated continuously across 60-second intervals using redundant multi-AZ synthetic health probes deployed in `us-east-1` and `eu-central-1`. A 1-minute interval is classified as **Unavailable** when any of the following conditions persist across the entire 60-second window:
- Greater than `5%` of authenticated HTTPS requests to `/v2/fleet/*` or `/v2/ota/*` return HTTP `5xx` or `ERR-503-POOL` errors.
- Greater than `5%` of authenticated robot MQTT `PUBLISH`/`SUBSCRIBE` frames on port `8883` fail with broker-side connection drops or `CONNACK` server-unavailable errors.
- Both availability zones of Acme's Fast DDS cloud discovery relay (`10.42.0.10:11811`) fail bidirectional RTPS participant liveliness probes.

## 3. Incident Severity Matrix & Response Time Commitments
| Priority | Operational Impact Criteria | First Response SLA | Status Update Cadence | Escalation Channel |
| --- | --- | --- | --- | --- |
| **P1 Critical** | Fleet-wide telemetry outage, `ERR-503-POOL` across production workers, or OTA boot-loop affecting >= 10% AMRs | **4 hours** (24/7/365 on-call) | Every 60 minutes | `#acme-oncall-ops` |
| **P2 High** | Single-region latency > 2,000ms, webhook HMAC verification failures (`ERR-401-TOKEN`), or delayed MCAP bag indexing | **12 hours** | Every 4 hours | `#acme-oncall-ops` |
| **P3 Normal** | Dashboard UI defects, single-robot pairing questions, or API documentation clarifications | **24 business hours** | Daily | Support Portal |

### 3.1 How Response Time Is Measured
Response SLA measures elapsed wall-clock time from ticket creation (`created_at` UTC) until an assigned Northwind Cloud SRE or Support Engineer posts a substantive initial diagnostic assessment and initiates active triage. Automated "ticket received" email receipts or auto-acknowledgment bots do NOT satisfy the first-response SLA commitment.

## 4. Service Credit Tiers & Claim Submission Rules
When verified Monthly Uptime Percentage drops below **99.9%**, Acme Robotics Corp is entitled to invoice service credits according to the schedule below (full submission artifacts and worked calculations appear in [`acme-sla-credits-pdf`](11_sla_credit_schedule.pdf)):

| Verified Monthly Uptime % | Service Credit % | Equivalent Monthly Downtime (30-Day Month) |
| --- | --- | --- |
| `>= 99.90%` | 0% (Target Met) | `<= 43.2 minutes` |
| `99.00%` to `99.89%` | **10% invoice credit** | `43.3 minutes` to `7.2 hours` |
| `< 99.00%` | **25% invoice credit** | `> 7.2 hours` |

### 4.1 Mandatory Claim Window & Conditions
- **15-Business-Day Deadline:** Acme's `billing_admin` must submit a formal SLA credit claim ticket within **15 business days** after the end of the affected calendar month. Claims filed on business day 16 or later are automatically declined.
- **Required Evidence Packet:** Attach exact UTC outage timestamps, affected region/endpoint hostnames, and redacted `acme-edge-ctl diag --since <UTC>` output.
- **Credit Application & Cap:** Approved credits are capped at **25%** of the affected monthly subscription invoice, apply strictly as offsets on the subsequent monthly invoice, and are never disbursed as cash refunds.

## 5. Boundary of Responsibility & Excluded Downtime
Because autonomous mobile robots operate across physical warehouse RF networks and cloud infrastructure, unavailability resulting from the following factors is excluded from Monthly Uptime calculations:
1. **Warehouse RF & Cellular Carriers:** Wi-Fi access point roaming packet loss, warehouse steel-rack RF shielding, local DHCP lease failures, or cellular carrier backhaul drops outside Northwind Cloud's VPC perimeter.
2. **Customer Network & Launch Misconfigurations:** Duplicate `ROS_DOMAIN_ID` collisions, firewall ACLs blocking UDP multicast `224.0.0.0/4` or TCP `8883`, or unthrottled LiDAR point-cloud loops triggering `ERR-429-THROTTLE` (`> 1,200 RPM`).
3. **Expired Robot Edge Certificates:** Units stored offline beyond 90 days whose TPM X.509 certificates expired without running `acme-edge-ctl cert renew`.
4. **Scheduled Maintenance & Emergency Security Patches:** Upgrades announced at least **72 hours** ahead in `#acme-oncall-ops`, plus emergency zero-day CVE kernel/broker patches lasting under 10 minutes with zero data loss.
5. **Single-AZ Preview Deployments:** Experimental dev/staging workspaces configured without multi-AZ relay failover.

## 6. Post-Incident Root Cause Analysis (RCA) & Escalation Runbook
For any P1 incident lasting longer than 30 minutes or any breach of the **4-hour** P1 response commitment:
1. **Automatic Hour-3 Escalation:** If a P1 ticket remains unacknowledged at Hour 3, PagerDuty pages the Northwind Cloud Edge Infrastructure Lead and Secondary SRE Backup simultaneously.
2. **Executive Bridge (`#acme-oncall-ops`):** For multi-warehouse outages impacting >50 AMRs, Northwind Cloud opens a dedicated Slack/bridge channel with Acme's Head of Fleet Operations within 60 minutes.
3. **Written RCA Within 5 Business Days:** The assigned Incident Commander publishes a Blameless Post-Mortem detailing the exact UTC timeline, contributing root causes, Prometheus `up{tenant="acme"}` metrics, affected AMR counts, and permanent corrective engineering actions.
4. **Disaster Recovery Linkage:** Full regional failover procedures targeting **30-minute RTO** and **5-minute RPO** are governed by [`acme-rb-dr-pdf`](12_runbook_failover_dr.pdf).

## 7. Worked SLA Credit & Incident Classification Examples
- **Example 1 (`ERR-503-POOL` P1 Incident — `TKT-1005`):** All `us-east` inference and telemetry workers return `ERR-503-POOL` for 62 consecutive minutes across both availability zones in a 30-day month (`43,200` minutes). Monthly Uptime = `((43,200 - 62) / 43,200) * 100 = 99.856%`. Because `99.856%` falls in `99.00%–99.89%`, Acme qualifies for a **10% invoice credit** if claimed within **15 business days**.
- **Example 2 (`ACME-DDS-104` Warehouse Wi-Fi Drop):** 18 AMRs lose `/scan` discovery after an IT team enables multicast isolation on warehouse Cisco APs. Because local RF/Wi-Fi multicast filtering lies outside Northwind Cloud's perimeter, this incident is classified as customer-side exclusion (though Support assists under P2/P3 guidance to switch to Fast DDS Discovery Server `10.42.0.10:11811`).
- **Example 3 (`ERR-401-TOKEN` Webhook Rotation — `TKT-1007`):** A webhook endpoint fails HMAC validation 80 hours after rotating signing secrets. Because Acme's dual-key grace window is `72 hours`, this is a customer receiver key-sync issue (`P2 High`, 12-hour response) rather than cloud downtime.

## 8. Multi-Region Telemetry Routing & Maintenance Governance
Northwind Cloud maintains active EMQX MQTT and Fast DDS discovery clusters in `us-east-1` (Virginia), `us-west-2` (Oregon warm standby), and `eu-central-1` (Frankfurt). To remain eligible for `acme-sla-v2` uptime credits, production robot fleets must configure DNS SRV / GeoDNS failover targets rather than pinning hard-coded IPv4 addresses of individual broker pods.

### 8.1 Scheduled Maintenance & Emergency Patching Policy
1. **Standard Maintenance Windows:** Scheduled broker upgrades or PostgreSQL schema migrations are announced at least **72 hours** in advance in `#acme-oncall-ops` and via webhook event `platform.maintenance.scheduled`. Standard upgrades run Sundays `03:00–05:00 UTC` with rolling connection draining so individual AMRs reconnect within 5–15 seconds.
2. **Zero-Day Security Patches:** Critical TLS 1.3 or Linux kernel security patches lasting less than 10 minutes per AZ without persistent data loss are excluded from downtime calculations.
3. **Telemetry Audit Trail:** Acme `security_auditor` users can download raw monthly synthetic probe availability reports directly from `/v2/sla/availability?month=YYYY-MM` to cross-verify internal outage logs before filing a claim.
