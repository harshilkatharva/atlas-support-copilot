# ADR-004: Strict Tenant Isolation Enforcement

- **Status:** Accepted (Amended — `FORCE RLS` & Least-Privilege Hardening)
- **Date:** 2026-12-09
- **Last Updated:** 2027-01-01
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

## Update / Amendment (`FORCE RLS`, Least-Privilege Role & Edge Isolation Sync)
- **Amendment Date:** 2027-01-01
- **Actual Repository Signatures & Test Toggle:** Concrete repository methods across PostgreSQL adapters are `search_keyword`, `get_document_hash`, `upsert_document_and_chunks` (`PGVectorStoreAdapter`), `get_context` / `append_messages` (`PostgresSessionStore`), `create_checkpoint` / `claim_pending_decision` (`PostgresApprovalStore`), and `list_traces` (`PostgresTraceStore`). The `C4` isolation-failure proof toggle is `enforce_tenant_filter=False`.
- **`FORCE ROW LEVEL SECURITY` + `atlas_app` Runtime Role (`core/db.py`, `postgres/init/`):** Tenant-scoped tables (`kb_documents`, `kb_chunks`, `chat_sessions`, `chat_messages`, `approval_requests`, `request_traces`) enable `FORCE ROW LEVEL SECURITY` keyed on `current_setting('app.current_tenant', true)`. Runtime workloads connect as non-superuser `atlas_app` (`NOSUPERUSER NOBYPASSRLS`) via `DATABASE_URL`, while schema DDL and role grants run separately via `DATABASE_ADMIN_URL`.
- **In-Process MCP & Edge Boundary Hardening (`app/routes/`):** `MCPServer` runs in-process over `MockAPIClient` -> `mock_api`, validating `expected_tenant_id` inside `validate_tool_arguments()`. `POST /ingest` canonicalizes target paths within `INGEST_KB_ROOT` and restricts `tenant_id="all"` to callers matching `INGEST_ADMIN_API_KEY`; `GET /budgets` projects strictly through `TenantBudgetResponse` without exposing platform totals.
