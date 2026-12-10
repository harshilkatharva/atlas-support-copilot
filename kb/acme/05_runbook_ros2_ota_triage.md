---
tenant: acme
doc_id: acme-rb-incident
title: Acme Robotics Corp ROS 2 DDS, MQTT Bridge & RAUC OTA Triage Runbook
doc_type: runbook
version: '1.2'
effective_date: '2026-06-01'
status: active
---

# Acme Robotics Corp ROS 2 DDS, MQTT Bridge & RAUC OTA Triage Runbook

## 1. End-to-End Telemetry & OTA Architecture Overview
Acme Robotics Corp's autonomous mobile robots (AMRs) run **ROS 2 Jazzy** inside hardened Linux containers on NVIDIA Jetson Orin NX modules. Every unit follows a four-layer telemetry and control architecture:
1. **Intra-Robot DDS Bus (RTPS):** LiDAR drivers, Nav2 planners, and wheel odometry controllers exchange topics locally via Fast DDS shared memory and UDP loopback.
2. **Edge Telemetry Bridge (`ros2_mqtt_bridge`):** Serializes selected `/tf`, `/odom`, `/battery_state`, and `/diagnostics` topics into Zstandard-compressed Protobuf frames and publishes over **mTLS TCP port `8883`**.
3. **Cloud Ingestion Workers (`edge-ingestor`):** Kubernetes-hosted EMQX brokers and stateless Go/Python worker pools in `us-east-1` and `eu-central-1` validate TPM device certificates, enforce the `1,200 RPM` API rate quota, and persist streams into TimescaleDB and S3 MCAP archives.
4. **RAUC A/B Firmware Engine (`rauc-agent`):** Downloads ECDSA-P256 signed rootfs bundles onto the inactive partition (`Slot A` or `Slot B`) and relies on `acme-healthcheck.service` (90-second post-boot timer) to mark updates healthy.

## 2. Error Code Catalog & Immediate Action Matrix
| Error Code | Layer | Root Cause Signature | Immediate Mitigation |
| --- | --- | --- | --- |
| `ERR-503-POOL` | Cloud Ingest Workers | `edge-ingestor` PgBouncer or EMQX worker pool saturated (`>4,000` conns) | Drain saturated pods, scale replicas to 16, page `#acme-oncall-ops` |
| `ERR-429-THROTTLE` | Telemetry API Gateway | Client burst exceeds `1,200 RPM` token bucket (or `1.5x` 10s burst) | Apply full-jitter backoff; downsample `/scan` from 20 Hz to 2 Hz |
| `ERR-401-TOKEN` | Webhook / REST Auth | Expired JWT or rotated HMAC key past `72h` dual-key grace window | Inspect `kid` header in `X-Acme-Signature`; load keys via `/v2/webhooks/keys` |
| `ACME-DDS-104` | ROS 2 DDS Discovery | Warehouse Wi-Fi AP drops UDP multicast `224.0.0.0/4` or `ROS_DOMAIN_ID` clash | Switch to Fast DDS Discovery Server `10.42.0.10:11811` |
| `ACME-MQTT-883` | mTLS Port 8883 | Revoked TPM cert, `>90d` expired cert, or duplicate MQTT `client_id` | Run `acme-edge-ctl cert renew` or deduplicate robot hostname |
| `ACME-OTA-412` | RAUC Bootloader | `ros2-bringup.service` crashed or missed 90s MQTT health ping post-OTA | Inspect `journalctl -b -1`, pin fallback slot via `rauc status` |

## 3. Playbook A — `ERR-503-POOL` (Worker Pool Saturation)
**Trigger:** Production AMRs or fleet API clients receive HTTP `503 Service Unavailable` with error code `ERR-503-POOL` (e.g., `TKT-1005` across `us-east` workers). Under `acme-sla-v2`, widespread `ERR-503-POOL` on production workers is a **P1 Critical** outage requiring initial engineering response within **4 hours** via `#acme-oncall-ops`.

### Diagnostic & Mitigation Procedure
1. Measure regional 503 blast radius in Prometheus:
   ```promql
   sum(rate(edge_ingestor_http_responses_total{tenant="acme",code="503"}[5m])) by (az)
   ```
2. Inspect pod health and PgBouncer queue depth:
   ```bash
   kubectl -n acme-prod get pods -l app=edge-ingestor -o wide
   kubectl -n acme-prod logs -l app=edge-ingestor --tail=100 | grep "ERR-503-POOL"
   ```
3. Identify whether saturation stems from PgBouncer connection exhaustion (`pool_wait_time_ms > 2000`) or an unthrottled warehouse reconnect storm after a facility Wi-Fi bounce.
4. Drain degraded pods and expand the warm pool immediately:
   ```bash
   kubectl -n acme-prod scale deployment/edge-ingestor --replicas=16
   ```
5. Enable EMQX connection pacing (`max_connect_rate=200/s`) if >50 robots are reconnecting simultaneously.
6. If multi-AZ synthetic probes fail continuously for `>= 5 minutes`, declare a regional disaster and execute [`acme-rb-dr-pdf`](12_runbook_failover_dr.pdf) (**30-minute RTO / 5-minute RPO**).

## 4. Playbook B — `ACME-DDS-104` (ROS 2 DDS Discovery Failure)
**Symptoms:** `ros2 topic list` returns empty inside onboard containers or only shows localhost nodes; Nav2 planners fail to discover `/scan`, `/tf`, or multi-robot coordination topics.

### Step 1: Verify `ROS_DOMAIN_ID` & Multicast Interface Flags
```bash
echo "ROS_DOMAIN_ID=$ROS_DOMAIN_ID"
ip link show wlan0 | grep MULTICAST
```
All cooperating nodes in a robot cell must share the exact integer `ROS_DOMAIN_ID` (default `42` for Acme fleets) and attach to an interface with `MULTICAST` enabled.

### Step 2: Run Native ROS 2 Multicast Probe
```bash
# Terminal 1 (Listener)
ros2 multicast receive

# Terminal 2 (Sender)
ros2 multicast send
```
If `Hello World!` packets fail to arrive, warehouse AP isolation or local firewall rules are blocking UDP multicast `224.0.0.0/4`. For lab test benches only:
```bash
sudo ufw allow in proto udp to 224.0.0.0/4
sudo ufw allow in proto udp from 224.0.0.0/4
```

### Step 3: Migrate to Fast DDS Discovery Server (Recommended Production Fix)
In dense warehouses (`> 30` AMRs on shared 5 GHz/6 GHz SSIDs), Simple Discovery Protocol (SDP) multicast triggers discovery storms. Switch the fleet to Acme's managed **Fast DDS Discovery Server** (`10.42.0.10:11811`):
```bash
export ROS_DISCOVERY_SERVER="10.42.0.10:11811"
ros2 daemon stop && ros2 daemon start
ros2 node list
ros2 topic info /diagnostics --verbose
```

## 5. Playbook C — `ACME-MQTT-883` & `ACME-OTA-412` (Bridge & RAUC Rollbacks)
### Diagnosing `ACME-MQTT-883`
1. Verify TCP/TLS connectivity and client certificate handshake against port `8883`:
   ```bash
   nc -zv mqtt.acme.northwind.cloud 8883
   mosquitto_sub -h mqtt.acme.northwind.cloud -p 8883      --cafile /etc/acme/ca.crt --cert /etc/acme/robot.crt --key /etc/acme/robot.key      -t "acme/fleet/+/diagnostics" -v
   ```
2. If a unit sat powered down in storage for `> 90 days`, its TPM X.509 certificate expired. Renew over maintenance VLAN:
   ```bash
   sudo acme-edge-ctl cert renew --bootstrap-token <one-time-token>
   sudo systemctl restart ros2-mqtt-bridge
   ```
3. Check QoS alignment: `/ota/status` topics require `RELIABLE` transient-local QoS; mismatched `BEST_EFFORT` subscriber profiles silently drop update acknowledgments.

### Diagnosing `ACME-OTA-412` (RAUC A/B Boot Slot Rollback)
When a firmware bundle flashes onto inactive `Slot B` and misses the 90-second `acme-healthcheck.service` heartbeat, U-Boot reverts to `Slot A` and logs `ACME-OTA-412`:
1. Inspect active partition status and logs from the failed previous boot:
   ```bash
   rauc status
   journalctl -b 0 -u ros2-bringup.service --no-pager
   journalctl -b -1 -u ros2-bringup.service --no-pager
   ```
2. Common causes: missing `libfastdds.so` ABI symbol, corrupted `/var/lib/acme/qos_cache`, or expired MQTT certificate blocking the post-boot health check.
3. If trapped in a boot loop, manually pin the last healthy slot:
   ```bash
   sudo rauc status mark-active other
   sudo reboot
   ```
4. Immediately halt fleet OTA promotion whenever `ring-0-canary` rollback rate exceeds `5%`.

## 6. Playbook D — `ERR-401-TOKEN` & `ERR-429-THROTTLE` Escalations
- **Webhook HMAC Failures (`ERR-401-TOKEN`, e.g., `TKT-1007`):** Inspect `kid` in `X-Acme-Signature`. Acme enforces a **72-hour dual-key grace window** when rotating webhook signing secrets. Confirm the customer's receiver fetches all active keys from `GET /v2/webhooks/keys` and keeps system NTP clock skew within `+/- 300s`.
- **API Burst Throttling (`ERR-429-THROTTLE`):** Standard `Pro Monthly` workspaces allow **1,200 RPM**. Instruct operators to batch `/diagnostics` updates every 5 seconds and use MQTT subscriptions instead of polling `/v2/fleet/state`.

## 7. Automated Triage Decision Tree & On-Call Escalation Handover
Use this decision flow during shift handovers in `#acme-oncall-ops`:
```text
[Alert Fired]
 ├── 1. Is HTTP 5xx / ERR-503-POOL > 5% across multiple AMRs?
 │    ├── YES -> Classify P1 (4h SLA). Scale edge-ingestor, inspect PgBouncer.
 │    │          If all AZs fail >= 5 min -> Execute DR Failover (30m RTO / 5m RPO).
 │    └── NO  -> Proceed to step 2.
 ├── 2. Are AMRs failing RAUC boot health checks (ACME-OTA-412)?
 │    ├── YES -> Pause canary ring rollout if > 5% fail; pull journalctl -b -1.
 │    └── NO  -> Proceed to step 3.
 ├── 3. Are onboard ROS 2 nodes missing topics (ACME-DDS-104)?
 │    ├── YES -> Run ros2 multicast receive/send; switch to ROS_DISCOVERY_SERVER.
 │    └── NO  -> Check ACME-MQTT-883 (90d TPM cert expiry) or ERR-429-THROTTLE (1200 RPM).
```
When escalating a P1 or P2 incident between US and EU shifts, always attach the output of `acme-edge-ctl diag --since <UTC_START>`, the affected `ticket_id`, current `edge-ingestor` replica count, and active mitigation status.
