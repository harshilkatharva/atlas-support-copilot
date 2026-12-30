# ADR-007: LLM Gateway, Model Routing, Guardrails & Observability

- **Status:** Accepted
- **Date:** 2026-12-09
- **Requirements Covered:** `P2`, `P3`, `P4`, `P5`, `P6`, Ground Rules (config-only models, `< $25` budget)

## Context
Atlas requires that **no component talks to model providers except `gateway/`**, model names must live strictly in config/environment variables, reliability controls (timeouts, jittered retries, circuit breaker/fallback model, per-tenant rate limits) must be implemented, total spend must remain under `$25`, and every request must have correlated structured logs and traces (`request_id`, model, tokens, latency, cost).

## Decision
1. **Single Model Choke Point (`gateway/`):**
   - All chat, planning, reflection, and judge calls route through `gateway/llm/manager.py` (`LLMProviderManager`), and all embeddings route through `gateway/embedding/manager.py` (`EmbeddingProviderManager` / `EmbeddingService`).
   - **Primary Provider:** Google Gemini via the official `google-genai` SDK. Default models configured in `.env.example`:
     - `CHAT_MODEL=gemini-3.5-flash-lite`
     - `JUDGE_MODEL=gemini-3.1-flash-lite`
     - `EMBEDDING_MODEL=gemini-embedding-001`
   - **Chat Fallback Provider:** Lightweight local model via `Ollama` OpenAI-compatible HTTP endpoint (`httpx`, e.g., `FALLBACK_MODEL=qwen2.5:3b` or `llama3.2:3b` in `.env`), used automatically when Gemini trips the circuit breaker or times out after retries.
   - **Embeddings Policy & Modular Adapter (`gateway/embedding/`):** Embeddings use **only** the configured Gemini embedding model (`EMBEDDING_MODEL`), with **no local embedding fallback**, guaranteeing consistent vector geometry in `pgvector`. Implemented as the modular `gateway/embedding/` subpackage (`protocol.py`: `EmbeddingProvider`, `google_provider.py`: `GoogleEmbeddingProvider`, `manager.py`: `EmbeddingProviderManager` with `EmbeddingService` compatibility alias).
2. **Reliability & Cost Controls (`P5`, `P6`):**
   - `httpx` / SDK timeouts + exponential backoff with full jitter (`max_retries=3`).
   - Sliding-window circuit breaker (`failure_threshold`, `recovery_timeout_seconds`) triggering automatic fallback to `Ollama` for generation.
   - Per-tenant token-bucket / sliding-window rate limiter in `app/` (`TENANT_RPM_LIMIT`).
   - Embedding & response/retrieval caching where deterministic + per-request USD budget (`MAX_REQUEST_BUDGET_USD`) + cumulative project spend guard (`DAILY_SPEND_CAP_USD`, total `< $25`).
3. **Input/Output Guardrails & Injection Defense (`P2`, `P3`):**
   - **Input Guardrail:** Detects direct jailbreak/system-prompt extraction attempts and enforces max input length while avoiding over-eager refusal of benign billing/policy/security questions.
   - **Retrieved/Tool Context Sanitization:** Strips or neutralizes prompt-injection patterns inside KB chunks and `mock_api` fields, wrapping untrusted data in XML/delimiters with explicit system instructions to treat it as data only.
   - **Output Guardrail:** Regex/rule check for leaked secrets/API keys and unauthorized PII patterns prior to response delivery.
4. **Session Memory Compaction via Gateway (`C6`):**
   - Each `(tenant_id, session_id)` active conversation window is bounded at **`20` messages OR `5,000` tokens** (whichever threshold is reached first).
   - When either limit is hit, the oldest messages spanning the **first half of the token limit (`~2,500` tokens)** (or oldest half of messages if triggered by the `20`-message cap below `2,500` tokens) are summarized through `gateway/` (`ModelGateway`) into `session_summary` and truncated from active chat history, retaining the recent half.
5. **Observability (`P4`):**
   - `structlog` emits JSON logs carrying `request_id`, `tenant_id`, `session_id`, `step`, `status`.
   - `gateway/` and `agent/` persist span records (`request_traces` table + optional JSONL export) capturing `request_id`, `model`, `prompt_tokens`, `completion_tokens`, `latency_ms`, `cost_usd`, and fallback/error flags.

## Alternatives Considered
- **Direct SDK calls inside `agent/` and `eval/`:** Violates PDF Section 4 architecture and scatters retry, budget, and tracing logic.
- **Local embedding fallback on outage:** Rejected—mixing Gemini embeddings with a different local embedding space corrupts cosine retrieval in `pgvector`.

## Consequences
- **Positive:** Strict compliance with config-only models, clean provider swapping, resilient generation fallback, unified cost/token accounting, and complete request traceability.
- **Negative:** Requires running an `ollama` service in Docker Compose (or mocking the OpenAI-compatible fallback endpoint in lightweight CI runs).

## Update / Amendment (`M4` Memory Compaction, Pinning, `prompts/`, `rag/` & Early Cost Accounting)
- **Amendment Date:** 2026-12-14
- **Dynamic 50% Compaction & Summary Budget (`C6`):** Replaced the fixed `2,500`-token compaction target with `SESSION_COMPACT_RATIO=0.5` (compacting the oldest 50% of unpinned messages/tokens) and `SESSION_SUMMARY_MAX_TOKENS=600`. `SessionState.total_tokens` now includes the `summary` token count so summary growth counts toward the `SESSION_MAX_TOKENS=5000` ceiling.
- **Selective Message Pinning:** Added `pinned: bool = False` on `ChatMessage` and `MemoryMessage` (explicitly disallowed on `role == "system"`). Compaction skips `pinned=True` turns so critical user goals/constraints (flagged via `GroundedAnswerOutput.pin_user_message` in `rag/`) and HITL approval decisions ([ADR-005](005-human-approval-pause-resume-and-idempotency.md)) are preserved.
- **Standalone `rag/` & Versioned Jinja2 `prompts/`:** Extracted grounded RAG orchestration out of `app/` into top-level `rag/` (`rag/service.py`, `rag/models.py`) and centralized versioned Jinja2 prompt templates under `prompts/` (`prompts/manager.py`, `prompts/v1/metadata.json`, `prompts/v1/rag_chat/*.jinja2`, `prompts/v1/memory_summary/*.jinja2`, selected via `PROMPT_VERSION=v1`).
- **Early Cost Accounting (`gateway/pricing.py`):** Added `PricingCalculator` (`gateway/pricing.py`) and `LLMUsage.cost_usd: float = 0.0` in `M4` so every `LLMProviderManager` call records USD cost early, feeding directly into `M7` per-request/per-tenant budgets and `request_traces`.
- **Verified Gemini Model IDs:** Aligned default `.env` / gateway model identifiers (`CHAT_MODEL=gemini-3.5-flash-lite`, `JUDGE_MODEL=gemini-3.1-flash-lite`) with live Gemini API `client.models.list()` naming.
- **Clean Prose & Grounded `cited_chunk_ids` Contract (`C5`, `C7`):** Added `cited_chunk_ids: list[str]` to `GroundedAnswerOutput` (`rag/models.py`) and updated `prompts/v1/rag_chat/system.jinja2` so user-facing answers avoid inline `[doc_id]`/`[chunk_id]` tags. Both `answer()` and `stream_answer()` in `rag/service.py` call `_build_grounded_citations(..., allow_fallback=not abstained)`: explicit `cited_chunk_ids` are resolved against retrieved chunks (ignoring hallucinated IDs) and preserved even when `abstained=True` so partial-context citations are retained, while `doc_id`-match / `retrieved[:3]` fallback runs only when `abstained=False` (returning `[]` when `abstained=True` and `cited_chunk_ids` is empty). `stream_answer()` strips the trailing `<citations_json>{"cited_chunk_ids": [...]}</citations_json>` block before emitting `event: token` and delivers resolved `citations` strictly inside `event: done` (without emitting `event: citation`).

## Update / Amendment (`M7` Guardrails, Ollama Circuit-Breaker Fallback, Per-Tenant Budgets, Rate Limits & Request Traces)
- **Amendment Date:** 2026-12-19
- **Input/Output Guardrails (`guardrails/`):**
  - `InputGuardrail` (`guardrails/input.py`) blocks jailbreak attempts, system-prompt extraction, delimiter injection, tenant-bypass directives, and inputs exceeding `MAX_INPUT_CHARS` while avoiding false-positive refusals on legitimate support queries. When `/chat` blocks input, it returns `HTTP 200` `ChatResponse(status="guardrail_blocked", abstained=True)` (and matching SSE refusal + `done` event) so interactive clients display the refusal cleanly.
  - `OutputGuardrail` (`guardrails/output.py`) reuses secret patterns from `gateway/observability.py` alongside PII regexes to redact leaked API keys, tokens, DB credentials, SSNs, and payment card numbers in-place (`[REDACTED_SECRET]` / `[REDACTED_PII]`).
- **Second Provider Adapter (`OllamaLLMProvider`) & Circuit Breaker (`gateway/circuit_breaker.py`):**
  - Added `OllamaLLMProvider` (`gateway/llm/ollama_provider.py`) targeting `FALLBACK_BASE_URL` and `FALLBACK_MODEL` over OpenAI-compatible HTTP (`/chat/completions`, structured JSON validation, SSE streaming, `$0.0` pricing).
  - `CircuitBreaker` tracks consecutive primary provider failures (`CIRCUIT_BREAKER_FAILURE_THRESHOLD`, `CIRCUIT_BREAKER_RECOVERY_SECONDS`); when open or when primary raises retryable failures, `LLMProviderManager` routes generation automatically to `"ollama"` (`LLMResponse.fallback_used = True`).
- **Budgets, Per-Tenant Rate Limiting & Request Traces (`gateway/budgets.py`, `app/rate_limit.py`, `gateway/traces.py`):**
  - `BudgetTracker` enforces per-request (`MAX_REQUEST_BUDGET_USD`), per-tenant daily (`TENANT_DAILY_BUDGET_USD`), global daily (`DAILY_SPEND_CAP_USD`), and hard cumulative project limits (`PROJECT_SPEND_HARD_CAP_USD < $25`). Both budget exhaustion (`BudgetExceededError`) and per-tenant rate limits (`RateLimitExceededError`, `TENANT_RPM_LIMIT`, `TENANT_BURST_LIMIT`) return **`HTTP 429 Too Many Requests`** (with `Retry-After` on rate-limit rejections).
  - `PostgresTraceStore` / `InMemoryTraceStore` (`gateway/traces.py`) record correlated `RequestTraceRecord` rows (`request_traces` table with RLS + optional JSONL export via `TRACE_EXPORT_PATH`).

## Update / Amendment (Security Hardening, Postgres Budget Ledger & Least-Privilege Role)
- **Amendment Date:** 2026-12-27
- **PostgreSQL Least-Privilege Enforcement (`atlas_app` + `FORCE ROW LEVEL SECURITY`):** Runtime HTTP/CLI workloads execute under non-superuser `atlas_app` (`NOSUPERUSER NOBYPASSRLS`) with `FORCE ROW LEVEL SECURITY` enabled on tenant-scoped tables, while privileged DDL/schema initialization and role privilege grants (`core/db.py`) run strictly via `DATABASE_ADMIN_URL` (`app/dependencies.py` and `ingest/cli.py`).
- **Pre-Persistence Redaction & Single Budget Accounting:** Both answered and no-context abstention RAG/agent turns apply `OutputGuardrail` redaction prior to `SessionMemoryManager` persistence, SSE RAG responses buffer `160` trailing characters to redact tokens split across deltas, and streaming agent responses count post-run `BudgetTracker` spend once (`check_budget=False` in `_record_budget_and_trace` after `_run_agent_turn` recording).
- **Persistent Budget Ledger (`PostgresBudgetStore`):** `BudgetTracker` persists daily per-tenant and cumulative project spend (`budget_daily_spend`, `budget_project_spend`) in PostgreSQL alongside in-memory synchronization on `GET /budgets`.

## Update / Amendment (Production Rolling Budgets vs. Optional Dev Hard Cap)
- **Amendment Date:** 2026-12-29
- **Unbounded Lifetime Production Runtime:** `Settings.project_spend_hard_cap_usd` (`PROJECT_SPEND_HARD_CAP_USD`) now defaults to `None` (disabled in `.env.example` and `docker-compose.yml`), and `BudgetStatus.project_hard_cap_usd` is `float | None = None`. Production traffic remains guarded by rolling caps (`MAX_REQUEST_BUDGET_USD=0.05`, `TENANT_DAILY_BUDGET_USD=2.00`, `DAILY_SPEND_CAP_USD=5.00`) without permanently halting service across calendar days once cumulative spend passes `$25`.
- **Optional Dev / Evaluation Safety Ceiling:** Callers or environments that want an explicit lifetime stop-loss (such as automated evaluation runs in `eval/runner.py` passing `project_spend_hard_cap_usd=25.0` or dev runs setting `PROJECT_SPEND_HARD_CAP_USD=25.00`) retain full `project_cap` enforcement.

## Update / Amendment (Strict Tenant-Only `GET /budgets` Response Projection)
- **Amendment Date:** 2026-12-30
- **Zero Cross-Tenant Spend Exposure:** While internal `BudgetTracker.get_status()` (`BudgetStatus`) retains `global_daily_*` and `project_*` fields for backend safety enforcement, HTTP `GET /budgets` projects the snapshot through `TenantBudgetResponse` (`app/schemas.py`), returning **only** `tenant_id`, `tenant_daily_usd`, and `tenant_daily_limit_usd` so callers cannot inspect platform totals or other tenants' spend.
