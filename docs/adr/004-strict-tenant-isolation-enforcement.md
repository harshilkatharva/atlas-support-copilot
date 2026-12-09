# ADR-004: Strict Tenant Isolation Enforcement

- **Status:** Accepted (User Confirmed)
- **Date:** 2026-12-09
- **Requirements Covered:** `C4`, `P3`, Business Rule Sec. 1

## Context
Atlas serves multiple business tenants (`acme`, `globex`, `initech`, `soylent` in the starter bundle; ~40 in production). Cross-tenant leakage of KB policies, session histories, tickets, orders, or refund approvals is a critical severity failure. Requirement `C4` specifically demands an automated cross-tenant test that **fails if the tenant filter is removed**.

## Decision
Enforce tenant isolation using **defense-in-depth across three layers**:
1. **API & Auth Boundary (`app/`):**
   - Every tenant-scoped request requires a validated `TenantContext` resolved from `X-Tenant-ID` (and optional per-tenant API key mapping in config/env). Unknown or mismatched tenant IDs fail fast with `401`/`403`.
2. **Database & Retrieval Layer (`retrieval/`, `app/`):**
   - Every repository function (`search_vector`, `search_fts`, `get_session`, `create_approval`, etc.) requires `tenant_id: str` as a **mandatory positional/keyword argument** with no default `None` and no unfiltered search method.
   - SQL queries enforce `WHERE tenant_id = :tenant_id` **prior** to vector/FTS ranking (`LIMIT`).
   - Additionally enable Postgres Row-Level Security (`RLS`) policies keyed on `current_setting('app.current_tenant', true)` as a second barrier.
   - For the `C4` verification test, an integration test explicitly verifies both: (a) cross-tenant queries return 0 foreign chunks/sessions, and (b) disabling the explicit `WHERE` filter in a dedicated test harness (`bypass_app_filter=True` without RLS superuser bypass or test-only toggle) causes the cross-tenant isolation assertion to fail—proving the filter actively guards data.
3. **MCP Tools & `mock_api` (`mcp_server/`, `mock_api/`):**
   - `get_ticket`, `get_order_status`, and `draft_refund` accept `tenant_id` explicitly from `TenantContext` (never purely LLM-invented without matching the session's `TenantContext`).
   - `mock_api` validates `X-Tenant-ID` / `tenant_id` against ticket/order ownership and returns `404`/`403` on mismatch.

## Alternatives Considered
- **Post-retrieval application filtering:** Rejected—top-`K` vector/FTS queries without SQL pre-filtering either leak foreign chunks if filter breaks or starve valid tenant results.
- **Database-per-tenant or schema-per-tenant:** Rejected—excessive migration and connection-pooling complexity for 4–40 tenants.

## Consequences
- **Positive:** Strong isolation across KB, sessions, approvals, and external mock API calls; satisfies `C4` and `P3` auditability.
- **Negative:** Requires plumbing `TenantContext` explicitly through every service and MCP call (worthwhile discipline).
