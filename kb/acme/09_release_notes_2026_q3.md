---
tenant: acme
doc_id: acme-rel-2026q3
title: "Acme Robotics Corp Platform Release Notes \u2014 Q3 2026"
doc_type: release_notes
version: '2026.3'
effective_date: '2026-07-15'
status: active
---

# Acme Robotics Corp Platform Release Notes — Q3 2026

## 1. Release Overview (`v2026.3`, Released 2026-07-15)
Platform release `2026.3` strengthens Acme Robotics Corp's production telemetry reliability and fleet operations tooling following the June 2026 upgrade to `acme-sla-v2` (99.9% uptime / 4-hour P1 SLA). Major additions include zero-downtime 72-hour dual-key webhook secret rotation, managed Fast DDS Discovery Server relays, Zstandard topic compression, predictive `ERR-503-POOL` saturation telemetry, and automated RAUC OTA canary circuit breakers.

## 2. Feature Highlights & Architecture Improvements
### 2.1 72-Hour Dual-Key Webhook Rotation
Workspace administrators can now rotate HMAC-SHA256 webhook signing secrets without dropping `fleet.ota.completed` or billing notifications. Every `X-Acme-Signature` header carries an explicit `kid=` tag (`t=...,kid=...,v1=...`), and both the previous and newly minted keys remain valid for **72 hours** (`acme-faq-api`). Consumers query `GET /v2/webhooks/keys` to cache all active `kid` secrets automatically.

### 2.2 Managed Fast DDS Discovery Server Relays (`10.42.0.10:11811`)
To eliminate UDP multicast discovery storms (`ACME-DDS-104`) on crowded warehouse Wi-Fi deployments, Acme workspaces now include managed Fast DDS Discovery Server endpoints in `us-east-1` and `eu-central-1`. Operators enable server-based discovery via `export ROS_DISCOVERY_SERVER="10.42.0.10:11811"`, reducing wireless control-plane multicast chatter by 94% in 100-robot fulfillment centers.

### 2.3 Adaptive Zstandard Topic Compression
`ros2_mqtt_bridge v2.3` introduces Zstandard frame compression on `/tf`, `/scan`, and `/costmap` topics, reducing cellular WAN egress volume by **42%** on average while adding `< 1.8 ms` p99 CPU latency on Jetson Orin NX.

## 3. Observability, Diagnostics & Canary Safety Guards
- **PgBouncer Saturation Alerts:** Added Prometheus histogram `edge_ingestor_pool_wait_ms` with predictive paging 5 minutes prior to `ERR-503-POOL` saturation (`> 2000ms` wait).
- **Automated Canary Rollout Circuit Breaker:** Multi-ring OTA deployments (`ring-0-canary` -> `ring-1-pilot` -> `ring-2-prod`) automatically halt and alert `#acme-oncall-ops` whenever `> 5%` of canary AMRs report `ACME-OTA-412` within 15 minutes of reboot.
- **One-Command SLA Diagnostics:** Added `acme-edge-ctl diag --since <UTC>` to bundle redacted MQTT and API error traces required for 15-business-day SLA credit claims (`acme-sla-credits-pdf`).
- **Quota Early Warning Webhooks:** Workspaces approaching the `100`-hour threshold in `acme-refund-v2` emit proactive `billing.usage.threshold_80` events.

## 4. Bug Fixes & Stability Enhancements
- **RAUC Health-Check Race Fix:** Resolved a race condition where `acme-healthcheck.service` occasionally invoked `rauc status mark-good` 2 seconds prior to MQTT QoS 1 `CONNACK` confirmation, causing silent stale boots.
- **MCAP Indexer Memory Leak:** Patched a streaming decompression buffer leak in `mcap-indexer` workers when processing multi-gigabyte `/velodyne_points` point clouds.
- **Burst Rate Limiter Precision:** Tuned Redis token-bucket Lua scripts for `1,200 RPM` (`ERR-429-THROTTLE`) so 10-second `1.5x` bursts no longer trigger false rejections on synchronized fleet startups.

## 5. Deprecations, Removals & Upgrade Notes
- **Deprecated:** Legacy v1 webhook envelopes omitting the `t=` timestamp field (scheduled for permanent removal in Q1 2027).
- **Removed:** Unencrypted MQTT port `1883` inside VPC peering endpoints; all edge bridges must connect over TLS 1.3 mTLS port `8883`.
- **Upgrade Verification:** After deploying `ros2_mqtt_bridge v2.3`, run `ros2 topic info /diagnostics --verbose` and confirm `QoS: RELIABLE` across `/ota/status` subscribers.

## 6. Reference Helm & Agent Configuration Diff (`v2026.3`)
Operators managing self-hosted edge bridge sidecars can apply the following `v2026.3` profile settings:
```yaml
bridge:
  mqtt_port: 8883
  compression: zstd
  zstd_level: 3
  fastdds_discovery_server: "10.42.0.10:11811"
  ota_healthcheck_timeout_sec: 90
  webhook_replay_window_sec: 300
```
For upgrade assistance or unexpected `ACME-DDS-104` regressions, contact `#acme-oncall-ops` with your `acme-edge-ctl diag` archive.

## 7. Telemetry Benchmark Results (`v2026.2` -> `v2026.3`)
Before promoting `2026.3` to all Acme production fleets, Northwind Cloud validated sustained throughput across a 150-robot synthetic warehouse benchmark (`us-east-1`):
- **MQTT WAN Egress Reduction:** Zstandard compression reduced average per-robot cellular egress from `41.2 KB/s` to `23.9 KB/s` (`-42.0%`), keeping warehouse LTE uplinks clear during concurrent map updates.
- **Discovery Convergence Time:** Switching from UDP multicast SDP to the managed Fast DDS Discovery Server reduced post-roam topic rediscovery latency across 50 AMRs from `6.4 seconds` (p95) to `380 milliseconds`.
- **Webhook Key Rotation Drop Rate:** Across 100,000 simulated webhook deliveries during a live 72-hour dual-key rotation window, `ERR-401-TOKEN` errors dropped to `0.00%` when consumers pulled keys from `GET /v2/webhooks/keys`.
- **Ingest Pool Resilience:** Predictive PgBouncer alerting triggered 6 minutes before queue saturation during 3x reconnect storms, allowing automated pod scaling before `ERR-503-POOL` impacted robot telemetry.

## 8. Migration Playbook for `ros2_mqtt_bridge v2.3`
1. Upgrade the Debian/container package on a 5-robot `ring-0-canary` warehouse slice first.
2. Add `fastdds_discovery_server: "10.42.0.10:11811"` to `/etc/acme/bridge.yaml` and export `ROS_DISCOVERY_SERVER` in `ros2-bringup.service`.
3. Rotate webhook secrets in Fleet Console and confirm both old and new `kid` keys verify cleanly during the 72-hour dual-key window.
4. Monitor `acme-edge-ctl diag --since 1h` for 2 hours to confirm zero `ACME-DDS-104` or `ACME-OTA-412` events before advancing `ring-1-pilot` and `ring-2-prod`.

## 9. Q3 2026 Security, API & Schema Changelog Summary
| Change ID | Component | Summary | Impacted Config / Endpoint |
| --- | --- | --- | --- |
| `ACME-2026.3-01` | Webhooks | 72-hour dual-key HMAC rotation with `kid=` tags | `GET /v2/webhooks/keys` |
| `ACME-2026.3-02` | DDS Relay | Managed Fast DDS Discovery Server in `us-east-1` & `eu-central-1` | `10.42.0.10:11811` |
| `ACME-2026.3-03` | MQTT Bridge | Adaptive Zstandard compression (`-42%` WAN egress) | `compression: zstd` |
| `ACME-2026.3-04` | OTA Guard | Automated canary halt when `ACME-OTA-412` exceeds `5%` | `#acme-oncall-ops` |
| `ACME-2026.3-05` | Diagnostics | Redacted diagnostic packager for 15-business-day SLA claims | `acme-edge-ctl diag` |
| `ACME-2026.3-06` | Quota Alerts | Proactive 80-hour webhook warning ahead of 100-hour refund cap | `billing.usage.threshold_80` |

## 10. Known Limitations & Workarounds in `v2026.3`
- **Multi-Warehouse NAT Hairpinning:** Robots behind carrier-grade NAT sharing a single public IPv4 must supply unique TPM device serials in the MQTT `client_id` field (`amr-<site>-<serial>`) to prevent `ACME-MQTT-883` session eviction.
- **Large Point-Cloud Indexing:** MCAP files exceeding `4 GB` per bag segment must enable `chunk_split_mb: 512` in `ros2_mqtt_bridge` so cloud indexers complete within standard `0.5x` compute-hour estimates.
- **Legacy v1 Webhook Consumers:** Consumers still expecting payloads without `t=` timestamps should migrate immediately ahead of Q1 2027 removal; use the Python `verify_acme_signature` helper in [`acme-faq-api`](08_faq_api_and_auth.md) to validate `t=`, `kid=`, and `v1=`.

## 11. Verification Checklist for Fleet Administrators
Before closing the Q3 2026 upgrade maintenance ticket, verify all four operational checks across your warehouse clusters:
1. Run `ros2 topic list` from a Nav2 container and confirm full discovery over `ROS_DISCOVERY_SERVER="10.42.0.10:11811"` with zero `ACME-DDS-104` warnings.
2. Trigger a test webhook key rotation in staging and confirm zero `ERR-401-TOKEN` drops during the 72-hour overlap window.
3. Confirm `acme-edge-ctl diag --since 15m` produces a valid redacted bundle cleanly.
4. Review Prometheus `edge_ingestor_pool_wait_ms` dashboards to verify baseline worker headroom.

## 12. Detailed Customer Migration Notes & Support Readiness
Before promoting `v2026.3` to multi-warehouse production sites, robotics platform leads should confirm that local CI/CD pipelines pin `ros2_mqtt_bridge >= 2.3.0`, update `.acme-sim.yaml` with `alert_threshold_hours: 80` so overnight simulation sweeps never breach the 100-hour refund ceiling unexpectedly, and verify that PagerDuty integration webhooks forward `#acme-oncall-ops` alerts for any `ACME-OTA-412` canary halt. Support teams reviewing Q3 telemetry anomalies should collect `acme-edge-ctl diag` bundles and `edge_ingestor_pool_wait_ms` snapshots prior to escalating to Edge SRE. In multi-region fleets spanning `us-east-1` and `eu-central-1`, operators must also verify that regional DNS records resolve to the nearest Fast DDS Discovery Server endpoint (`10.42.0.10:11811` in US or `10.44.0.10:11811` in EU) so cross-Atlantic RTPS discovery round-trips never inflate navigation planner startup times or trigger spurious `ACME-DDS-104` warnings during shift handovers. Additionally, confirm `billing_admin` contacts remain subscribed to `#acme-oncall-ops` maintenance notices so 72-hour scheduled upgrade windows never surprise night-shift warehouse supervisors.
