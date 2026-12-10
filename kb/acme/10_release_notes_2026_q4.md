---
tenant: acme
doc_id: acme-rel-2026q4
title: "Acme Robotics Corp Platform Release Notes \u2014 Q4 2026"
doc_type: release_notes
version: '2026.4'
effective_date: '2026-10-15'
status: active
---

# Acme Robotics Corp Platform Release Notes — Q4 2026

## 1. Release Overview (`v2026.4`, Released 2026-10-15)
Platform release `2026.4` delivers active-warm multi-region disaster recovery for Acme Robotics Corp's fleet registry and telemetry pipeline, introduces scheduled edge sleep metering (`acme-edge-ctl sleep`) to help teams stay below the `100`-hour refund cap, and adds tamper-evident 365-day JSONL audit exports for security and billing operations.

## 2. Active-Warm Regional Failover (`30m RTO / 5m RPO`)
Northwind Cloud upgraded Acme's disaster recovery standby in `us-west-2` from cold snapshot restores to an active-warm PostgreSQL + EMQX cluster:
- **Recovery Time Objective (RTO):** Improved from 60 minutes to **30 minutes** (`acme-rb-dr-pdf`).
- **Recovery Point Objective (RPO):** Guaranteed **<= 5 minutes** via continuous WAL shipping and dual-region S3 MCAP bag mirroring.
- **Thundering Herd Jitter:** `ros2_mqtt_bridge v2.4` adds `5–45s` randomized reconnect jitter during GeoDNS failovers to prevent `ERR-503-POOL` bursts when 150+ AMRs switch VIPs simultaneously.

## 3. Scheduled Maintenance Sleep (`acme-edge-ctl sleep`)
To prevent parked warehouse fleets from accumulating `0.05` hour/robot-hour idle heartbeat consumption against the `100`-hour refund eligibility threshold in `acme-refund-v2`, `acme-edge-ctl v2.4` introduces scheduled sleep windows:
```bash
sudo acme-edge-ctl sleep --schedule "22:00-06:00 UTC" --preserve-tpm-session
```
While active, idle heartbeat metering pauses automatically while retaining TPM mTLS session state for sub-second morning reconnection. Overnight warehouse security pings can still wake individual units on demand via local LAN Wake-on-LAN.

## 4. Structured 365-Day Audit Exports & Billing Traceability
- **JSONL Audit Log Export:** `billing_admin` and `security_auditor` roles can export 365 days of signed JSONL logs covering RAUC OTA deployments, webhook key rotations, and human-in-the-loop refund approval decisions (`approved` / `rejected` + reviewer rationale).
- **Idempotent Refund Audit Fields:** Every refund draft record now records `approval_id`, `idempotency_key`, `reviewer_id`, and `acme-refund-v2` verification telemetry.
- **SLA Credit Worksheet Generator:** Added `acme-edge-ctl sla-report --month 2026-11` to pre-compute monthly uptime percentages from local edge connection logs ahead of the 15-business-day claim deadline.

## 5. Bug Fixes, Performance & Upgrade Checklist
- **PgBouncer Connection Reuse:** Reduced median `edge-ingestor` transaction checkout latency by 34% under peak 1,200 RPM bursts.
- **EST Certificate Renewal Retry:** Fixed an edge case where robots resuming from sleep after 89 days waited until the next reboot before initiating `RFC 7030` certificate rotation (`ACME-MQTT-883`).
- **Mandatory Upgrade Cache Clear (`v2.2` -> `v2.4`):** Clear stale QoS caches before restarting the bridge daemon:
  ```bash
  rm -rf /var/lib/acme/qos_cache && sudo systemctl restart ros2-mqtt-bridge
  ```
- **Support Escalation:** Report any Q4 bridge, sleep-schedule, or failover regressions directly in `#acme-oncall-ops`.

## 6. End-of-Year 2026 Compatibility & Rollout Schedule
| Component | Minimum Supported Version | End-of-Support Date | Notes |
| --- | --- | --- | --- |
| `ros2_mqtt_bridge` | `v2.3+` (recommended `v2.4`) | 2027-03-31 (`v2.2` EOL) | Required for GeoDNS jitter & Zstd |
| `acme-edge-ctl` | `v2.4+` | Rolling | Adds `sleep` and `sla-report` |
| `rauc-agent` | `v1.11+` | 2027-06-30 | ECDSA-P256 verification mandatory |
| Webhook Envelope | `v2` (`t=`, `kid=`, `v1=`) | 2027-03-31 (`v1` EOL) | 72-hour dual-key rotation |

## 7. Detailed Failover Drill Metrics (`us-east-1` -> `us-west-2`)
During the October 2026 production game-day drill for `v2026.4`, Northwind Cloud SREs simulated a complete loss of `us-east-1` ingress across 120 active warehouse AMRs:
- **Minute 00:00:** Synthetic multi-AZ probes recorded `> 5%` `ERR-503-POOL` failures; `#acme-oncall-ops` incident channel opened automatically.
- **Minute 00:05:** Automated failover gate verified `pg_stat_replication` lag at `38 seconds` (well within the **5-minute RPO**).
- **Minute 00:09:** Primary `edge-ingestor` fenced; `us-west-2` standby PostgreSQL promoted and warm EMQX nodes scaled from 3 to 12.
- **Minute 00:12:** GeoDNS `mqtt.acme.northwind.cloud` flipped to `us-west-2` VIP (`TTL 30s`).
- **Minute 00:19:** `99.2%` of AMRs reconnected cleanly with `5–45s` jitter and zero `ERR-429-THROTTLE` bursts—beating the **30-minute RTO** target by 11 minutes.

## 8. Customer Action Items Before Q1 2027
1. **Enable Nightly Sleep Schedules:** Fleet teams on `Starter`, `Pro`, or `Business` plans evaluating new sites should configure `acme-edge-ctl sleep` immediately to preserve margin under the **100-hour** cap in `acme-refund-v2`.
2. **Adopt `v2` Webhook Envelopes:** Migrate any legacy integrations still omitting `t=` replay timestamps prior to `2027-03-31`.
3. **Verify `acme-edge-ctl sla-report`:** Confirm `billing_admin` users can generate monthly uptime exports ahead of the **15-business-day** credit claim deadline.

## 9. Q4 2026 Release Changelog & Component Matrix
| Change ID | Subsystem | Description | Target / SLA Impact |
| --- | --- | --- | --- |
| `ACME-2026.4-01` | Disaster Recovery | Active-warm PostgreSQL + EMQX standby in `us-west-2` | **30m RTO / 5m RPO** |
| `ACME-2026.4-02` | Edge Metering | Scheduled `acme-edge-ctl sleep` pauses `0.05x` heartbeat meter | Protects `<= 100h` refund cap |
| `ACME-2026.4-03` | Reconnect Pacing | `5–45s` randomized reconnect jitter in `ros2_mqtt_bridge v2.4` | Prevents `ERR-503-POOL` bursts |
| `ACME-2026.4-04` | Compliance Audit | 365-day signed JSONL exports for OTA, keys, and refund approvals | SOC 2 Type II evidence |
| `ACME-2026.4-05` | SLA Tooling | Automated `acme-edge-ctl sla-report` monthly uptime calculator | Simplifies 15-day claims |
| `ACME-2026.4-06` | Cert Lifecycle | Fixed 89-day EST renewal trigger after prolonged `sleep` cycles | Eliminates `ACME-MQTT-883` |

## 10. Detailed Upgrade Instructions (`v2.3` -> `v2.4`)
Follow this rolling upgrade sequence per warehouse site:
1. Drain active cloud simulation containers and verify `usage_hours` telemetry counters are quiescent.
2. Push `ros2_mqtt_bridge v2.4` and `acme-edge-ctl v2.4` to `ring-0-canary` (5 AMRs) via RAUC OTA.
3. Clear legacy QoS caches (`rm -rf /var/lib/acme/qos_cache && sudo systemctl restart ros2-mqtt-bridge`) and monitor `journalctl -u ros2-bringup.service` for 90 seconds until `rauc status` reports `Slot active: good`.
4. Configure overnight sleep windows (`sudo acme-edge-ctl sleep --schedule "22:00-06:00 UTC" --preserve-tpm-session`) for non-24/7 staging robots.
5. Verify `acme-edge-ctl sla-report --month 2026-11` executes without permission errors under a `billing_admin` API key.

## 11. Frequently Asked Questions on `v2026.4`
- **Does `acme-edge-ctl sleep` break RAUC OTA rollouts?** No. Scheduled OTA bundles wait until the morning wake window (`06:00 UTC`) unless an operator triggers an immediate Wake-on-LAN override.
- **Does GeoDNS failover require restarting onboard ROS 2 nodes?** No. `ros2_mqtt_bridge` handles DNS re-resolution and reconnect jitter transparently without interrupting local Fast DDS intra-robot navigation loops.
- **How does `acme-edge-ctl sla-report` interact with `acme-sla-credits-pdf`?** It exports redacted 1-minute synthetic probe and broker disconnection summaries aligned to UTC month boundaries, giving `billing_admin` teams the exact evidence bundle required inside the **15-business-day** SLA claim window.
- **Where are JSONL audit exports stored and verified?** Exports stream directly from `/v2/audit/export` with SHA-256 checksum manifests covering 365 days of OTA, webhook key rotation, and human refund approval (`approved` / `rejected`) events.
- **Does `v2026.4` alter any refund policy thresholds?** No. Refund eligibility remains strictly governed by `acme-refund-v2` (**14 calendar days**, **<= 100 compute hours**, `status == "paid"`), and `acme-edge-ctl sleep` simply helps staging fleets conserve compute hours below that cap.
- **How should operators test `us-west-2` failover readiness before warehouse go-live?** Schedule a non-disruptive staging simulation using `acme-edge-ctl failover-sim --region us-west-2` on a canary robot bench, verify 5–45s reconnect jitter behaves cleanly without `ERR-429-THROTTLE`, and confirm `/v2/audit/export` logs the simulated cutover event cleanly in JSONL format.
- **What happens to in-flight MCAP bag uploads during a regional failover?** `ros2_mqtt_bridge v2.4` checkpoints multipart chunk offsets locally on NVMe `/var/lib/acme/mcap_spool` and resumes pending S3 uploads automatically once `us-west-2` confirms primary status within the 30-minute RTO window, ensuring zero telemetry gap beyond the 5-minute RPO guarantee across all active warehouse fleets.
