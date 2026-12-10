---
tenant: initech
doc_id: initech-faq-api
title: Initech Financial Tech Ledger API, Webhooks & Auth FAQ
doc_type: faq
version: '1.3'
effective_date: '2026-05-15'
status: active
---

# Initech Financial Tech Ledger API, Webhooks & Auth FAQ

## 1. Ledger Rate Limits & Batching (`800 RPM` / `ERR-429-THROTTLE`)
### Q: What is Initech's production API rate limit?
Initech production workspaces enforce **800 requests per minute (RPM)** (`13.3 req/s` sustained) with a 10-second burst allowance of **1.25x**. Exceeding `800 RPM` returns HTTP `429 Too Many Requests` (`ERR-429-THROTTLE`) with a `Retry-After` header.

### Q: How can high-volume treasury systems stay below `800 RPM` during EOD clearing?
Group up to 100 balanced Debit/Credit legs inside a single `POST /v2/ledger/batches` call rather than dispatching 100 individual `POST /v2/ledger/postings` requests. Each batch executes inside a single serializable PostgreSQL ACID transaction.

## 2. Webhook Signatures & Strict 24-Hour Dual-Key Rotation Grace Window
### Q: How does Initech sign outbound settlement webhooks (`settlement.posted`, `ach.returned`)?
Every webhook carries an `X-Initech-Signature` header (`t=<unix>,kid=<key_id>,v1=<hmac_sha256_hex>`).

### Q: How long is Initech's webhook secret rotation grace window?
Because Initech handles financial ledger notifications, **Initech enforces a strict 24-hour dual-key grace window** (the shortest grace period on Northwind Cloud). Both the old `kid` and new `kid` remain valid for **24 hours** after rotation; after hour 24, tokens signed with the old key fail immediately with `ERR-401-TOKEN`.

### Q: Why did our CI or webhook consumer throw `ERR-401-TOKEN` (`TKT-3004`)?
1. The consumer did not fetch the rotated key within the **24-hour** dual-key window (`GET /v2/webhooks/keys`).
2. Clock skew exceeded `+/- 120 seconds` relative to `t=`.
3. The receiver parsed JSON before computing HMAC instead of hashing raw UTF-8 HTTP request bytes.

## 3. Outbound Idempotency & Inbound Event Deduplication
### Q: How do we prevent double-posting if `POST /v2/ledger/postings` times out?
Always pass a deterministic v4 UUID `Idempotency-Key` header. Initech caches the HTTP status and body for **72 hours**. Retrying with identical parameters returns the original ledger transaction ID safely; changing the dollar amount or account with the same key returns HTTP `409` (`INI-LEDGER-409`).

### Q: How do we handle duplicate or out-of-order inbound webhooks (`INI-WHK-403`)?
Wrap `INSERT INTO processed_events (event_id)` (`UNIQUE` constraint) and your ledger journal insert in a **single database transaction**, return `200 OK` on unique-key violation, and refetch `GET /v2/settlements/{id}` when events arrive out of order.

## 4. Reference Python Verification & RBAC Matrix
```python
import hashlib
import hmac
import time

def verify_initech_webhook(header: str, raw_body: bytes, keys: dict[str, bytes]) -> bool:
    kv = dict(item.split("=", 1) for item in header.split(","))
    ts = int(kv["t"])
    if abs(time.time() - ts) > 120:
        return False
    secret = keys.get(kv["kid"])
    if secret is None:
        return False
    expected = hmac.new(secret, f"{ts}.".encode("utf-8") + raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, kv["v1"])
```

| RBAC Role | Read Ledger Balances | Post Batches | Approve Refunds & SLA Claims | Audit Exports |
| --- | --- | --- | --- | --- |
| `ledger_viewer` | Yes | No | No | No |
| `settlement_operator` | Yes | Yes | No | Read DLQ logs |
| `billing_admin` | Summary | No | View `ORD-*`, claim SLA credits, review refunds | Billing events |
| `security_auditor` | No | No | No | 365-day JSONL export |

## 5. Frequently Asked Questions — NACHA Cutoffs & TLS Standards
### Q: What is the daily same-day NACHA ACH cutoff window?
Batches submitted prior to **`16:45 EST`** (`America/New_York`) enter same-day clearing; submissions after `16:45 EST` defer automatically to the next Federal Reserve banking day (`INI-ACH-502` warning if forced same-day).

### Q: Which TLS and SSO standards are enforced?
All APIs enforce **TLS 1.3** (`TLS_AES_256_GCM_SHA384`). `Team Monthly` supports SAML 2.0 and OIDC SSO with hardware MFA enforcement for `settlement_operator` and `billing_admin` roles.

## 6. Frequently Asked Questions — Firewall Allowlists, SDKs & Troubleshooting
### Q: Which outbound ports and endpoints must treasury VPC firewalls allow?
| Endpoint / Port | Protocol | Purpose | Required? |
| --- | --- | --- | --- |
| `api.initech.northwind.cloud:443` | HTTPS / TLS 1.3 | Ledger postings, batches & webhook key retrieval | Mandatory |
| `settlement-gw.initech.northwind.cloud:443` | HTTPS / mTLS | ACH & Fedwire ISO-20022 status polling | Mandatory |
| `audit.initech.northwind.cloud:443` | HTTPS / TLS 1.3 | 365-day JSONL regulatory archive export | Optional |

### Q: Which Python and Go SDKs support 72-hour `Idempotency-Key` retries automatically?
Use `initech-ledger-sdk >= 2.4` (Python `3.12+` async `httpx`) or `initech-go >= 1.9`. Both SDKs generate v4 UUID `Idempotency-Key` headers automatically on mutating `POST` requests, respect `Retry-After` headers on `ERR-429-THROTTLE` (`800 RPM`), and back off with full jitter on `INI-ACH-502` or `ERR-503-POOL` up to 3 attempts.

### Q: What four-point checklist resolves most API, auth, and webhook incidents?
1. Confirm webhook receivers fetch active `kid` secrets from `GET /v2/webhooks/keys` inside Initech's strict **24-hour** dual-key grace window and keep NTP skew within `+/- 120 seconds` (`ERR-401-TOKEN`).
2. Confirm inbound webhook consumers wrap `INSERT INTO processed_events (event_id)` (`UNIQUE`) and journal writes inside a single ACID database transaction (`INI-WHK-403`).
3. Batch multi-leg Debit/Credit postings (`POST /v2/ledger/batches`) to stay under **800 RPM** (`ERR-429-THROTTLE`).
4. Ensure outbound transfers reuse identical v4 UUID `Idempotency-Key` values on network retries and mint fresh keys for distinct amounts (`INI-LEDGER-409`).

## 7. Frequently Asked Questions — Audit Trails, Sandbox & Batch Limits
### Q: What is the maximum number of journal legs permitted in a single `POST /v2/ledger/batches` request?
Each atomic batch accepts up to **100 Debit/Credit entries** (`<= 256 KB` JSON payload) and executes inside a single serializable PostgreSQL ACID transaction. Batching 100 entries reduces API quota consumption by 100x against the **800 RPM** rate ceiling (`ERR-429-THROTTLE`).

### Q: How do we verify our webhook signature parser handles the `24-hour` rotation window before production cutover?
Run `ini-cli webhook test-rotation --endpoint https://your-service/webhooks` in `ini-cli sandbox`. It dispatches alternating payloads signed with `kid_prev` and `kid_next` to verify your receiver queries `GET /v2/webhooks/keys`, rejects timestamps older than `120 seconds`, and handles `processed_events` idempotently (`INI-WHK-403`).

### Q: Where compliance officers audit API key rotations and human refund approvals?
`security_auditor` roles can export 365 days of tamper-evident JSONL records from `GET /v2/audit/export?days=365`, filtering by `event_type=auth.key_rotated` or `event_type=refund.approval_decision`.

### Q: How are `settlement_operator` hardware MFA challenges enforced on SSO?
When `Team Monthly` integrates Okta or Microsoft Entra ID via SAML 2.0 / OIDC, workspace policy mandates FIDO2/WebAuthn hardware keys for `settlement_operator` and `billing_admin` logins prior to approving refund drafts, rotating HMAC webhook secrets, or triggering `settlement_dlq` replays.

### Q: What HTTP status codes indicate payload vs. auth vs. rate-limit issues?
- `401 ERR-401-TOKEN`: Expired OIDC bearer token, NTP skew `> 120s`, or HMAC key past the **24-hour** dual-key grace window.
- `403 INI-WHK-403`: Invalid webhook HMAC signature or cross-tenant resource access attempt.
- `409 INI-LEDGER-409`: Unbalanced Debit/Credit batch or `Idempotency-Key` reused with altered transfer parameters.
- `429 ERR-429-THROTTLE`: Exceeded **800 RPM** sustained ledger quota (`13.3 req/s` with `1.25x` 10s burst).
- `502 INI-ACH-502`: Upstream Fedwire or NACHA gateway timeout or post-`16:45 EST` clearing cutoff deferral (`settlement_dlq` retry safe with matching `Idempotency-Key`).
- `503 ERR-503-POOL`: Settlement batch worker saturation during end-of-day clearing windows; retry with full-jitter backoff and escalate P1 stalls to `#initech-settlement-noc` (`8-hour` first response SLA under `initech-sla-v2`). Always include your `ini-diag --since <UTC>` archive and affected `batch_id` references when escalating clearing stalls so `#initech-settlement-noc` can triage within Initech's 8-hour P1 SLA and verify `settlement_dlq` safety before replaying any deferred Fedwire or NACHA clearing batches onto live Federal Reserve settlement networks.
