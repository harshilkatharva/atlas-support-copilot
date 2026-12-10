---
tenant: acme
doc_id: acme-faq-api
title: Acme Robotics Corp Telemetry API, Webhooks & Edge Auth FAQ
doc_type: faq
version: '1.3'
effective_date: '2026-06-01'
status: active
---

# Acme Robotics Corp Telemetry API, Webhooks & Edge Auth FAQ

## 1. API Rate Limits & Burst Handling (`ERR-429-THROTTLE`)
### Q: What is Acme Robotics Corp's default production API rate limit?
Standard Acme `Pro Monthly` workspaces enforce **1,200 requests per minute (RPM)** (`20 req/s` sustained) with a 10-second burst allowance of **1.5x** (`30 req/s`). `Starter Monthly` permits `600 RPM`, and `Business Monthly` permits `2,400 RPM`.

### Q: What HTTP response does Northwind Cloud return when the rate limit is exceeded?
Exceeding the token bucket returns HTTP `429 Too Many Requests` with JSON error payload `ERR-429-THROTTLE` and a `Retry-After` response header in seconds. Clients must apply full-jitter exponential backoff and replace REST polling loops against `/v2/fleet/state` with persistent MQTT subscriptions.

### Q: Are MQTT `PUBLISH` frames counted against the 1,200 RPM REST quota?
No. MQTT telemetry streaming on port `8883` is metered against plan robot counts and `usage_hours`, whereas the `1,200 RPM` token bucket governs HTTPS control-plane REST endpoints (`/v2/fleet/*`, `/v2/ota/*`, `/v2/bags/*`).

## 2. Webhook Signatures & 72-Hour Dual-Key Rotation Grace Window
### Q: How are outbound Acme webhooks signed?
Every webhook delivery (`fleet.ota.completed`, `robot.fault.raised`, `billing.order.updated`) includes an `X-Acme-Signature` header formatted as:
```text
X-Acme-Signature: t=1765270000,kid=key_2026_12,v1=8d14c93a7b...
```
The signature is computed as `HMAC-SHA256(secret_for_kid, f"{t}.{raw_body}")`.

### Q: What is the webhook secret rotation grace window?
When an administrator rotates a webhook signing secret in Fleet Console, **both the previous secret and the newly issued secret remain valid simultaneously for a 72-hour dual-key grace window**. After exactly **72 hours**, the legacy `kid` expires permanently.

### Q: Why did our webhook endpoint start returning `ERR-401-TOKEN` after rotation (e.g., `TKT-1007`)?
Common causes include:
1. Hardcoding a single static secret in environment variables instead of resolving the `kid=` parameter dynamically via `GET /v2/webhooks/keys`.
2. Rolling out the new secret to only a subset of receiver containers before the **72-hour** window expires.
3. Server NTP clock drift exceeding `+/- 300 seconds` relative to the `t=` replay timestamp.
4. Parsing `request.json()` and re-serializing before computing HMAC instead of hashing the exact raw UTF-8 HTTP request body bytes.

## 3. Robot Edge Authentication (TPM 2.0 X.509 mTLS)
### Q: How do AMRs authenticate to `mqtt.acme.northwind.cloud:8883`?
Each robot uses an ECDSA-P256 private key sealed inside its hardware TPM 2.0 enclave and authenticates via mutual TLS (`mTLS`) on TCP port `8883`. Static shared passwords are not permitted in production.

### Q: How long are robot device certificates valid, and how do they renew?
The `acme-edge-ctl` daemon automatically renews device certificates every **90 days** via EST (`RFC 7030`). If an AMR remained powered off in warehouse storage for more than 90 days and fails with `ACME-MQTT-883`, run:
```bash
sudo acme-edge-ctl cert renew --bootstrap-token <one-time-token>
sudo systemctl restart ros2-mqtt-bridge
```

### Q: What happens if a robot's TPM certificate is compromised or stolen?
An `ota_operator` or `security_auditor` can revoke the serial number immediately in Fleet Console (`POST /v2/devices/{id}/revoke`). OCSP stapling drops active MQTT sessions within 60 seconds and rejects reconnects with `ACME-MQTT-883`.

## 4. Single Sign-On (SSO) & Workspace RBAC Roles
### Q: Which SSO protocols are supported for Acme operators?
`Business Monthly` and `Enterprise` workspaces support **SAML 2.0** (Okta, Microsoft Entra ID, Google Workspace) and **OIDC** with automated SCIM group synchronization.

### Q: What RBAC roles control fleet and billing permissions?
| Role Name | Fleet Telemetry & MCAP | RAUC OTA Rollouts | Billing & Refund Approvals | Audit Logs |
| --- | --- | --- | --- | --- |
| `fleet_viewer` | Read-only | None | None | None |
| `ota_operator` | Read-only | Stage & promote canaries | None | Read OTA events |
| `billing_admin` | Summary metrics | None | View `ORD-*`, file SLA claims, approve refunds | Read billing events |
| `security_auditor` | None | None | None | Export 365d JSONL logs |

## 5. Reference Webhook Verification Snippet (Python 3.12)
Customers troubleshooting `ERR-401-TOKEN` can verify `X-Acme-Signature` against the active key map (`kid -> secret`) using constant-time comparison:
```python
import hashlib
import hmac
import time

def verify_acme_signature(header: str, raw_body: bytes, keys_by_kid: dict[str, bytes]) -> bool:
    parts = dict(item.split("=", 1) for item in header.split(","))
    ts = int(parts["t"])
    if abs(time.time() - ts) > 300:
        return False
    secret = keys_by_kid.get(parts["kid"])
    if secret is None:
        return False
    signed_payload = f"{ts}.".encode("utf-8") + raw_body
    expected = hmac.new(secret, signed_payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, parts["v1"])
```
Always rotate keys smoothly by keeping both the old and new `kid` entries loaded in `keys_by_kid` throughout the **72-hour dual-key grace window**.

## 6. REST Endpoint Pagination, Idempotency & Error Payloads
### Q: How should fleet dashboards paginate large robot inventories?
`GET /v2/fleet/robots` supports cursor pagination (`limit=100`, `cursor=<opaque_token>`). Avoid high-offset SQL scans (`offset=10000`), which count against your `1,200 RPM` API token bucket at 2x weight during peak warehouse shift changes.

### Q: Which mutating REST endpoints require an `Idempotency-Key` header?
`POST /v2/ota/rollouts` and `POST /v2/devices/{id}/commands` accept an optional UUID `Idempotency-Key` header cached for 24 hours. If a warehouse LTE modem drops mid-HTTP response, safely retry with the identical `Idempotency-Key` to avoid triggering duplicate RAUC partition flashes.

### Q: What does a standard `ERR-429-THROTTLE` JSON response look like?
```json
{
  "error": "ERR-429-THROTTLE",
  "message": "Workspace acme exceeded 1200 RPM sustained quota.",
  "retry_after_seconds": 4,
  "limit_rpm": 1200,
  "burst_multiplier": 1.5
}
```
Parse `retry_after_seconds` and add `0–500ms` random jitter before retrying.

## 7. Frequently Asked Questions — Firewall Ports & IP Allowlisting
### Q: Which outbound TCP/UDP ports must warehouse firewalls permit?
| Port / Protocol | Direction | Service | Required? |
| --- | --- | --- | --- |
| `TCP 443` | Outbound | REST Fleet API, OTA bundle S3 presigned URLs, EST cert renewal | Mandatory |
| `TCP 8883` | Outbound | EMQX mTLS Telemetry Broker (`mqtt.acme.northwind.cloud`) | Mandatory |
| `UDP/TCP 11811` | Outbound | Managed Fast DDS Cloud Discovery Server (`10.42.0.10:11811`) | Recommended |
| `UDP 224.0.0.0/4` | LAN Only | Local intra-robot ROS 2 Simple Discovery multicast | Local LAN only |
| `TCP 1883` | Blocked | Unencrypted legacy MQTT | Deprecated / Disabled |

If corporate security policies prohibit opening outbound UDP on warehouse VLANs, configure `ROS_DISCOVERY_SERVER` over TCP port `11811` (`fastdds_tcp_transport: true`) and rely exclusively on mTLS port `8883` for cloud telemetry.

## 8. SDK Versions, Client Retries & Troubleshooting Checklist
### Q: Which Python and C++ client libraries are officially supported?
Acme ships `acme-fleet-sdk` for Python `3.11+` (`async`/`httpx`) and `rclcpp` / `ros2_mqtt_bridge` packages for Ubuntu 24.04 Noble (`ROS 2 Jazzy`). Both SDKs automatically honor `Retry-After` headers on `ERR-429-THROTTLE` and retry transient `ERR-503-POOL` responses up to 3 times with full jitter.

### Q: What quick checklist resolves 90% of API and webhook tickets?
1. Confirm `X-Acme-Signature` verifies against all active `kid` secrets within the **72-hour dual-key grace window** (`ERR-401-TOKEN`).
2. Confirm REST polling does not exceed **1,200 RPM** (`ERR-429-THROTTLE`); switch live dashboards to MQTT subscriptions.
3. Confirm robot TPM certificates have not expired past **90 days** offline (`ACME-MQTT-883`).
4. Confirm warehouse firewalls allow outbound `TCP 443`, `TCP 8883`, and `TCP/UDP 11811`.
5. Confirm webhook HTTP handlers return `200 OK` within 5 seconds before running heavy downstream warehouse ERP database writes, avoiding retry storms.
6. Confirm TLS 1.3 cipher suites (`TLS_AES_256_GCM_SHA384` or `TLS_CHACHA20_POLY1305_SHA256`) are enabled on custom reverse proxies terminating webhook traffic or proxying REST fleet queries, and verify OCSP stapling remains active.
