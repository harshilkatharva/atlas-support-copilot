# Atlas Support Copilot — Business Rules & Operational Invariants

This document defines the domain rules and non-negotiable system invariants for **Atlas**. Any change to these invariants requires an explicit architecture review and an update to both this document and the corresponding ADR.

---

## 1. Multi-Tenant Isolation Rules (`C4`, `P3`)
1. **Registered Tenants (Starter Bundle):** `acme`, `globex`, `initech`, `soylent` (canonical lowercase tenant slugs; production design supports ~40 business tenants).
2. **Mandatory Tenant Context:** Every `/chat`, `/ingest`, `/approvals`, `/approvals/{id}/decision`, `/sessions/{id}`, `/traces`, `/budgets`, retrieval query, session read/write, and MCP tool call MUST carry a validated `tenant_id`.
3. **Zero Cross-Tenant Data Access:**
   - Vector + FTS queries MUST filter by `tenant_id` inside SQL before ranking (`WHERE tenant_id = %s` / `:tenant_id`), reinforced by Postgres `FORCE ROW LEVEL SECURITY` under non-superuser runtime role `atlas_app` (`NOSUPERUSER NOBYPASSRLS`).
   - `POST /ingest` MUST canonicalize target paths within `INGEST_KB_ROOT` and restrict `tenant_id="all"` ingestion to callers authenticated via `INGEST_ADMIN_API_KEY`.
   - Session memory, approval checkpoints, and `mock_api` lookups (`/tickets/{id}`, `/orders/{id}`, `/refunds/draft`) MUST reject cross-tenant resource IDs with `404 Not Found` or `403 Forbidden` (never returning another tenant's payload).
   - No runtime repository method may expose an unfiltered cross-tenant search path.

---

## 2. Knowledge Base & Policy Versioning Rules (`C2`, `C5`)
1. **Version Precedence (`active` over `superseded`):**
   - Each KB document carries metadata: `tenant`, `doc_id`, `title`, `doc_type`, `version`, `effective_date`, `status` (`active` | `superseded`), and optional `supersedes`.
   - When multiple versions of a policy exist for the same tenant (e.g., `v1.0` superseded by `v2.0`), retrieval and reflection MUST prioritize `status = 'active'` and the newest `effective_date`.
   - Superseded policies MUST NEVER be cited as current policy unless the user explicitly asks for historical comparison (and even then must be clearly labeled as superseded).
2. **Evidence Grounding & Abstention (`C5`):**
   - Policy, SLA, and runbook answers MUST cite specific retrieved sources (`doc_id`, `section`, `version`).
   - If retrieved context (after hybrid search + reranking) does not support the answer, Atlas MUST explicitly state that the knowledge base does not contain sufficient information instead of guessing or extrapolating.

---

## 3. Per-Tenant Support & Refund Domain Invariants
*(Exact numeric thresholds live in each tenant's authoritative `kb/<tenant>/refund_policy*.md|pdf` and `sla_terms*.md|pdf`; Atlas must read them from retrieved KB evidence rather than hardcoding tenant policy numbers in Python.)*

1. **Multi-Step Eligibility Checks (`A3`):**
   - Before drafting a refund, Atlas MUST:
     1. Look up the order (`get_order_status`) and/or ticket (`get_ticket`) for the authenticated tenant.
     2. Retrieve that tenant's **active** refund policy from the KB.
     3. Verify eligibility criteria (purchase window, usage/compute-hour caps, plan exclusions, order payment status) against tool output + active policy.
2. **Ineligible Orders:** If an order does not satisfy the tenant's active refund policy, Atlas MUST explain why (citing the policy section and order data) and MUST NOT invoke `draft_refund`.

---

## 4. Human-in-the-Loop Approval & Idempotency (`A4`, `A7`)
1. **Mandatory Gate for State-Changing Tools:**
   - Read-only tools (`get_ticket`, `get_order_status`) execute autonomously within agent loop caps.
   - Any state-changing tool (`draft_refund`) MUST pause execution before calling `mock_api` and persist an `approval_requests` checkpoint in Postgres.
2. **Pause Response Contract:**
   - When paused for approval, `/chat` (and SSE) MUST return:
     - A clear user-facing `answer` summarizing verified order/ticket details and policy eligibility findings with citations, **AND**
     - Explicit human-review status (`status: "awaiting_approval"`, `pending_action.approval_id`, `review_status: "pending_human_review"`) informing the user that the refund request is paused under human review prior to submission.
3. **Single-Execution Idempotency & Decision Feedback to Session:**
   - Resuming via `POST /approvals/{approval_id}/decision` MUST atomically claim checkpoints (`WHERE status IN ('pending', 'execution_failed')`, transitioning `pending -> executing -> approved` or `execution_failed` on approve, or `pending -> rejected` on reject) so duplicate approvals cannot draft duplicate refunds.
   - `draft_refund` MUST send an `idempotency_key` tied to `approval_id` to `mock_api`.
   - On **both `approve` and `reject`**, the human decision (`approved` | `rejected`), `reviewer_id`, and reviewer `description` (`comment`) MUST be returned back to the originating `session_id` (persisted as a `pinned=True` assistant message in Postgres `chat_messages` via `memory/postgres_store.py`, surviving subsequent compaction, and returned in `ApprovalDecisionResponse` with `approval_id`, `tenant_id`, `session_id`, `status`, `decision`, `reviewer_id`, `description`, `draft_id`, `tool_output`, and `decided_at`).
4. **Validated Arguments (`A7`):**
   - All tool arguments MUST pass strict Pydantic v2 validation (positive `amount_usd`, valid tenant-scoped `order_id`, non-empty `reason`) before approval checkpoint creation or execution.

---

## 5. Bounded Execution, Guardrails, Rate Limits & Budget Caps (`A2`, `A5`, `P2`, `P5`, `P6`)
1. **Agent Loop Hard Caps (`A2`, `A5`):**
   - `MAX_AGENT_STEPS` (default `6`)
   - `MAX_TOKENS_PER_REQUEST` (config-driven, e.g., `12000`)
   - `MAX_WALL_CLOCK_SECONDS` (config-driven, e.g., `30s`)
   - `MAX_REFLECTION_REVISIONS` (config-driven, e.g., `2`)
2. **Session Memory Bounds, Dynamic Compaction & Selective Pinning (`C6`):**
   - Per `(tenant_id, session_id)` active history is bounded by **`20` messages (`SESSION_MAX_MESSAGES`) OR `5,000` tokens (`SESSION_MAX_TOKENS`)** (whichever limit is hit first). `SessionState.total_tokens` MUST include both active message tokens and the `session_summary` token count so summary growth is tracked against the `5,000`-token cap.
   - When either limit is reached, compaction targets **`SESSION_COMPACT_RATIO=0.5`** (the oldest 50% of **unpinned** messages/tokens) and summarizes them via `gateway/` (`LLMProviderManager`) using versioned `prompts/` templates within **`SESSION_SUMMARY_MAX_TOKENS=600`**, updating `session_summary` and retaining the remaining unpinned + all pinned turns.
   - **Selective Pinning (`pinned: bool = False`):** `ChatMessage` and `MemoryMessage` support `pinned=True` for critical user goals/constraints (e.g., via `GroundedAnswerOutput.pin_user_message` in `rag/`) and human-approval decisions (`A4`). Compaction MUST skip `pinned=True` messages, and `pinned=True` is **explicitly disallowed on `role == "system"`** (system prompts remain outside user/history pinning).
   - **Pre-Persistence Output Redaction:** Both answered and abstained turns in `rag/` and `agent/` MUST pass `OutputGuardrail` redaction before persisting user queries or assistant responses to `SessionMemoryManager`.
   - **Persisted Turn Citations:** Grounded non-empty `citations` resolved for an assistant turn in `rag/` or `agent/` MUST be persisted in that assistant `MemoryMessage.metadata["citations"]` so `GET /sessions/{session_id}` and Web UI history reload retain source citations.
3. **Prompt Injection & Guardrails (`P2`, `P3`):**
   - Retrieved KB chunks and tool outputs are strictly untrusted data wrapped in isolation delimiters; instructions embedded inside documents or tickets MUST NEVER trigger tool calls or override system policy.
   - Output guardrail scans for unauthorized PII/secrets leakage while avoiding over-eager refusal of legitimate support queries.
4. **Reliability & Cost Controls (`P5`, `P6`):**
   - Per-tenant rate limit enforced at the FastAPI layer via `TenantRateLimiter` (`TENANT_RPM_LIMIT` / `TENANT_BURST_LIMIT`, config defaults `60` RPM / `10` burst).
   - `gateway/` enforces `BudgetTracker` rolling caps (`max_request_budget_usd`, `tenant_daily_budget_usd`, `daily_spend_cap_usd`) plus an optional cumulative `project_spend_hard_cap_usd` (`None` / disabled by default for production runtime so cross-day traffic is never permanently locked out, while dev/eval runs can opt in via `PROJECT_SPEND_HARD_CAP_USD` or an explicit cap such as `25.0` USD) exactly once per completed request across JSON and SSE endpoints, `CircuitBreaker` (`circuit_breaker_failure_threshold=3`, `circuit_breaker_recovery_seconds=30.0`), jittered retries, and automatic fallback from primary Gemini (`CHAT_MODEL` via `.env`) to the lightweight local Ollama model (`OllamaLLMProvider` / `FALLBACK_MODEL` via `.env`) for generation.
   - `GET /budgets` exposes strictly the authenticated tenant's own daily budget view (`tenant_id`, `tenant_daily_usd`, `tenant_daily_limit_usd`) and MUST NOT expose `global_*` or `project_*` spend totals or platform caps to tenant callers.
   - Embeddings use the configured Gemini embedding model only (no local embedding fallback, preventing vector-space mismatch).
5. **Privilege Separation & Reference Date Consistency:**
   - Privileged PostgreSQL DDL (`initialize_schema` and role privilege grants) executes via `DATABASE_ADMIN_URL` in both app startup and `ingest.cli`, while runtime data access uses `DATABASE_URL` (`atlas_app` under `FORCE ROW LEVEL SECURITY`).
   - Prompt rendering injects real UTC date by default (`REFERENCE_UTC_DATE` unset); evaluation and starter-bundle Compose runs may configure `REFERENCE_UTC_DATE=2026-12-09` so static `orders.json` / `tickets.json` eligibility windows match `questions.csv`.
