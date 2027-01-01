# Atlas Support Copilot — System & Subsystem Flows

> **Flow Governance Rule:** Per project governance, Mermaid execution diagrams are recorded **only after** the corresponding subsystem is implemented, executed, and observed at runtime. Each section below provides a concise flow description now and holds the verified Mermaid diagram slot for its milestone.

---

## 1. Overall Application Flow (Complete End-to-End Architecture Verified through `M8`)
- **Short Description (`M4`–`M7` Verified):** Users interact through the Small Web UI (`GET /`, `GET /ui` serving `app/static/index.html` + `app/static/app.js` with `mode="agent"`), `app/sse_client.py`, or HTTP clients (`POST /chat` JSON & SSE supporting `mode="rag"` and `mode="agent"`, `GET /approvals`, `POST /approvals/{approval_id}/decision`, `GET /traces`, `GET /budgets`, `POST /ingest`, `GET /sessions/{session_id}`, `GET /healthz`, `GET /readyz`). FastAPI (`app/main.py` wiring `app/dependencies.py` and `app/routes/` modules `system.py`, `ingest.py`, `chat.py`, `approvals.py`, `observability.py`, `sessions.py`) attaches `X-Request-ID`, validates `TenantContext` via `resolve_tenant_context()`, enforces `TenantRateLimiter` (`429` + `Retry-After`) and pre-flight `BudgetTracker.check_request_budget()` (`429`), screens input via `GuardrailService.inspect_input()` (returning `status="guardrail_blocked"`, `abstained=True` on blocked inputs), and delegates `/chat` either to `RAGChatService` (`mode="rag"`) or `AgentRuntime` + `ApprovalService` + `EvidenceReflector` (`mode="agent"`). LLM generation routes through `LLMProviderManager` (`CircuitBreaker` failover to `OllamaLLMProvider` + `PricingCalculator`), redacts secrets/PII via `GuardrailService.inspect_output()`, updates `BudgetTracker.check_and_record()`, and persists `RequestTraceRecord` rows in `PostgresTraceStore` / `InMemoryTraceStore`.
- **Verified End-to-End Flow Diagram (`M4`–`M7` — FastAPI Edge, Guardrails, Rate Limits, Budgets, `rag/` & `agent/`, Approvals & Traces):**

```mermaid
flowchart TD
    Client["Small Web UI (GET /, app/static/app.js) / app/sse_client.py / HTTP Client"] --> Edge["FastAPI app/main.py (X-Request-ID middleware + exception handlers) -> app/dependencies.py (ensure_initialized)"]
    Edge --> Routes{"Router (app/routes/)"}

    Routes -- "GET /healthz, /readyz" --> Sys["system.py -> HealthResponse / ReadyResponse (config + db_health_check)"]
    Routes -- "POST /ingest" --> Ing["ingest.py -> IngestionPipeline.ingest_directory() -> PGVectorStoreAdapter"]
    Routes -- "GET /sessions/{id}" --> Sess["sessions.py -> resolve_tenant_context() -> SessionMemoryManager.get_context()"]
    Routes -- "GET /approvals, POST /approvals/{id}/decision" --> Appr["approvals.py -> ApprovalService.list_pending() / decide() (pinned session update)"]
    Routes -- "GET /traces, /budgets" --> Obs["observability.py -> TraceStore.list_traces() / TenantBudgetResponse"]

    Routes -- "POST /chat" --> AuthRL["chat.py: resolve_tenant_context() + verify_body_tenant() + enforce_tenant_rate_limit()"]
    AuthRL --> PreBudget{"BudgetTracker.check_request_budget()"}
    PreBudget -- "Exceeded" --> Err429["429 BudgetExceededError"]
    PreBudget -- "OK" --> InGuard{"GuardrailService.inspect_input()"}

    InGuard -- "Blocked" --> BlockTrace["_record_budget_and_trace(check_budget=False) -> 200 status='guardrail_blocked' (JSON or SSE token+done)"]
    InGuard -- "Allowed" --> ModeGate{"body.mode?"}

    ModeGate -- "rag" --> RagExec["RAGChatService.answer() / _stream_rag_events() (rag/service.py + prompts/ + memory/)"]
    ModeGate -- "agent" --> AgentExec["_run_agent_turn() / _stream_agent_events(): AgentRuntime.run() + ApprovalService.create_checkpoint()"]

    RagExec --> Gateway["LLMProviderManager (GoogleLLMProvider + CircuitBreaker -> OllamaLLMProvider fallback + PricingCalculator)"]
    AgentExec --> Gateway
    Gateway --> OutGuard["GuardrailService.inspect_output() (redact secrets/PII in-place)"]
    OutGuard --> PostRec["BudgetTracker.check_and_record() + TraceStore.record(RequestTraceRecord)"]
    PostRec --> OutResp["Return ChatResponse JSON or SSE (plan, tool_call, token, approval_required, done)"]
```

- **Subsystem Details:** `ingest/` (Section 2), `retrieval/` (Section 3), `memory/` + `gateway/llm/` + `rag/` internals (Section 4), `agent/` + `mcp_server/` (Section 5), `agent/approvals/` (Section 6), `guardrails/` + `gateway/` resilience/budgets/traces (Section 7), and `eval/` (Section 8).

---

## 2. Ingestion Pipeline (`ingest/`) — `C2`
- **Short Description:** Reads `.md` and `.pdf` files from `kb/<tenant>/` using **Docling** (`DocumentConverter` for both Markdown and PDF layout/table/OCR conversion) + YAML frontmatter / `pymupdf` metadata lookup, strips page banners and page-1 metadata lines, checks `content_hash` idempotency, chunks via **Docling** `HybridChunker` (`OpenAITokenizer` + `tiktoken`) with `[title > section | version | effective_date | status]` breadcrumbs, batches Gemini embeddings through `gateway.embedding` (`EmbeddingProviderManager` / `EmbeddingService` -> `GoogleEmbeddingProvider`), and upserts into PostgreSQL + `pgvector` (`kb_documents`, `kb_chunks`).
- **Verified Flow Diagram (`M3`):**

```mermaid
flowchart LR
    CLI["ingest.cli / IngestionPipeline.ingest_directory()"] --> Disc["discover_kb_files(kb_dir, tenant_id)"]
    Disc --> Parse["parse_document(): Docling DocumentConverter (.md + .pdf) + frontmatter/page-1 metadata"]
    Parse --> HashCheck{"!force_reindex and store.get_document_hash() == content_hash?"}
    HashCheck -- "Yes" --> Skip["Skip unchanged doc (result.skipped += 1)"]
    HashCheck -- "No" --> Chunk["chunk_document(): Docling HybridChunker + OpenAITokenizer + breadcrumb prefix"]
    Chunk --> Embed["EmbeddingProviderManager (EmbeddingService) -> EmbeddingProvider / GoogleEmbeddingProvider (Gemini, batched + retries)"]
    Embed --> Upsert[("PGVectorStoreAdapter.upsert_document_and_chunks() -> kb_documents + kb_chunks (RLS, HNSW, GIN tsv)")]
```

---

## 3. Retrieval & Sanitization (`retrieval/`) — `C3`, `C4`, `P3`
- **Short Description:** `RetrievalService.search()` validates non-empty `tenant_id`, dispatches `hybrid` / `dense` / `sparse` search via `PGVectorStoreAdapter` (mandatory SQL `WHERE tenant_id = %s` prior to ranking + `app.current_tenant` RLS), degrades `hybrid` to `search_keyword()` if Gemini embeddings fail, fuses via `reciprocal_rank_fusion()` (`k=60`, active-version boost), optionally reranks with `CrossEncoderReranker`, and neutralizes indirect prompt injections via `sanitize_chunk_text()`.
- **Verified Flow Diagram (`M3`):**

```mermaid
flowchart TD
    Req["RetrievalQuery(tenant_id, query, search_mode, rerank, sanitize)"] --> ValTenant{"Valid non-empty tenant_id?"}
    ValTenant -- "No" --> ErrTenant["Raise TenantIsolationError"]
    ValTenant -- "Yes" --> Mode{"search_mode"}

    Mode -- "sparse" --> FTSOnly["PGVectorStoreAdapter.search_keyword() (WHERE tenant_id = %s + RLS)"]
    Mode -- "dense or hybrid" --> EmbedQ["EmbeddingProviderManager.embed_query() (EmbeddingService, LRU cache + Gemini)"]
    EmbedQ -- "EmbeddingError / Timeout / ConnectionError (hybrid)" --> Degrade["Log RETRIEVAL_DEGRADED_SPARSE -> search_keyword()"]
    EmbedQ -- "OK (dense)" --> VecOnly["PGVectorStoreAdapter.search_vector() (WHERE tenant_id = %s + RLS)"]
    EmbedQ -- "OK (hybrid)" --> Gather["asyncio.gather(search_vector(), search_keyword())"]
    Gather --> RRF["reciprocal_rank_fusion(k=60, active_version_boost=1.25, superseded_penalty=0.75)"]

    FTSOnly --> RerankGate
    Degrade --> RerankGate
    VecOnly --> RerankGate
    RRF --> RerankGate{"rerank && enable_reranking && reranker?"}

    RerankGate -- "Yes" --> Rerank["CrossEncoderReranker.rerank() (asyncio.to_thread)"]
    Rerank -- "Exception" --> Slice["Fallback: pre-rerank top_k slice"]
    RerankGate -- "No" --> Slice

    Rerank --> SanitizeGate{"query.sanitize?"}
    Slice --> SanitizeGate
    SanitizeGate -- "Yes" --> Sanitize["sanitize_chunk_text() -> replace INJECTION_PATTERNS + set injection_detected"]
    SanitizeGate -- "No" --> Resp["Return RetrievalResponse"]
    Sanitize --> Resp
```

---

## 4. LLM Gateway, Session Memory & RAG Chat Flows (`gateway/llm/`, `gateway/pricing.py`, `memory/`, `prompts/`, `rag/`) — `C5`, `C6`
- **Short Description:** `RAGChatService` (`rag/service.py`) handles `mode="rag"` turns using `PromptTemplateManager` (`prompts/v1/rag_chat/*.jinja2`), `parse_structured_output(GroundedAnswerOutput)` (with `_detect_insufficient_prefix()` fallback), `build_grounded_citations(..., allow_fallback=not abstained)`, and SSE `<citations_json>` trailer stripping (`_split_clean_stream_text()` / `_extract_stream_citations_trailer()`). `SessionMemoryManager` (`memory/manager.py`) validates `(tenant_id, session_id)`, rejects `pinned=True` on `role == "system"`, counts tokens via `TiktokenCounter` (`HeuristicTokenCounter` fallback), and persists turns in `PostgresSessionStore` (`chat_sessions`, `chat_messages` with `WHERE tenant_id = %s` + RLS, tracking `total_tokens = sum(message.token_count) + summary_tokens`) or `InMemorySessionStore`. When `len(messages) > 20` or `total_tokens > 5000`, `_compact_session()` calls `_select_dropped_indices()` (`session_compact_ratio=0.5` of unpinned turns while keeping `pinned=True` turns chronologically), renders `memory_summary/*.jinja2`, calls `LLMProviderManager.complete(max_tokens=600)` (with `CircuitBreaker` failover to `OllamaLLMProvider`, `PricingCalculator` setting `LLMUsage.cost_usd`, and `_extractive_summary()` fallback), bounds the summary via `_bound_summary_tokens()`, and commits atomically via `replace_compacted_session()`.
- **Verified Flow Diagram (`M4`–`M7` — Dynamic 50% Unpinned Compaction, Selective Pinning, `PromptTemplateManager`, `CircuitBreaker` & `PricingCalculator`):**

```mermaid
flowchart TD
    Entry["SessionMemoryManager.add_turn() / add_messages()"] --> Val["_validate_keys() + reject pinned system role + TokenCounter.count_message()"]
    Val --> Append[("store.append_messages() -> PostgresSessionStore (WHERE tenant_id = %s + RLS, total_tokens includes summary_tokens)")]
    Append --> BoundCheck{"len(messages) <= 20 and total_tokens <= 5000?"}

    BoundCheck -- "Yes" --> Done["Return SessionState (uncompacted)"]
    BoundCheck -- "No" --> Split["_select_dropped_indices(): oldest unpinned covering session_compact_ratio=0.5 (skip pinned=True)"]
    Split --> AnyDropped{"Any unpinned turns selected?"}
    AnyDropped -- "No" --> Done
    AnyDropped -- "Yes" --> SumGate{"llm_service available?"}

    SumGate -- "Yes" --> RenderSum["PromptTemplateManager.render_memory_summary_prompts(max_tokens=600)"]
    RenderSum --> LLMSum["LLMProviderManager.complete(max_tokens=600) -> GoogleLLMProvider (or OllamaLLMProvider fallback) + PricingCalculator"]
    LLMSum -- "Exception / Empty" --> Extractive["_extractive_summary(existing_summary, dropped)"]
    SumGate -- "No" --> Extractive

    LLMSum -- "OK" --> BoundSum["_bound_summary_tokens(summary_max_tokens=600)"]
    Extractive --> BoundSum
    BoundSum --> Replace[("store.replace_compacted_session(summary, retained incl. pinned=True, compacted_count + 1, summary_tokens)")]
    Replace --> ReturnCompacted["Return compacted SessionState (total_tokens = retained + summary_tokens)"]
```

---

## 5. Agent Runtime, MCP Resilience & Evidence Reflection (`agent/`, `mcp_server/`) — `A1`, `A2`, `A3`, `A5`, `A6`, `A7`
- **Short Description (`M5`–`M6` Verified):** `AgentRuntime.run()` (`agent/runtime.py`) loads `SessionMemoryManager.get_context()`, discovers tools via `MCPToolClient.list_tools()`, generates and logs `ExecutionPlan` (`AgentPlanner.create_plan()` -> `ObservabilityEvent.AGENT_PLAN_CREATED`) before execution, and splits `StepExecutor.build_step_batches()` into `read_batches` (`retrieve_kb`, `call_mcp_tool`, `ask_user`, with `parallel_group` executed concurrently via `asyncio.gather()`) and `approval_batches` (`request_approval`). `ExecutionBudgetGuard` enforces hard limits (`max_agent_steps=6`, `max_tokens_per_request=12000`, `max_wall_clock_seconds=30.0`), while `StepExecutor` auto-hydrates linked orders via `auto_hydrate_order()` when `get_ticket` returns `order_id` and calls `MCPToolClient.call_tool()` (`validate_tool_arguments()` -> `execute_with_retry()` with backoff on transient `503`/`504`, fast-fail on `403`/`409`/`ToolValidationError`, and `ToolTimeoutError` handling). For `tool_lookup`/`refund_workflow` intents, `ObservationRefiner.refine()` runs bounded `NextStepDecision` follow-ups (and sets `skip_planned_approvals=True` if `REFINE` concludes ineligibility). Remaining `approval_batches` set `state.status="awaiting_approval"` with `PendingApprovalAction`. Finally, `_synthesize_and_finalize()` runs `AnswerSynthesizer.synthesize()` (`GroundedAnswerOutput` + `build_grounded_citations`), `EvidenceReflector.verify_and_revise()` (up to `max_reflection_revisions=2` rounds against isolated `<untrusted_source_context>` and `<untrusted_tool_output>` evidence), `_resolve_final_status()`, and `persist_turn()`.
- **Verified Flow Diagram (`M5`–`M6`):**

```mermaid
flowchart TD
    Start["AgentRuntime.run(mode='agent')"] --> Plan["MCPToolClient.list_tools() -> AgentPlanner.create_plan() (log AGENT_PLAN_CREATED)"]
    Plan --> Clarify{"intent == needs_clarification and no steps?"}
    Clarify -- "Yes" --> AskUser["_finish_ask_user() -> status='awaiting_user_input'"]
    Clarify -- "No" --> Batches["StepExecutor.build_step_batches() -> read_batches + approval_batches"]

    Batches --> Guard{"ExecutionBudgetGuard.check_cap(steps, tokens, wall_clock)"}
    Guard -- "Cap Hit" --> CapSynth{"can_partial_synthesize() (steps cap only)?"}
    CapSynth -- "Yes" --> Partial["AnswerSynthesizer.synthesize(cap_reached_note) -> status='cap_exceeded'"]
    CapSynth -- "No" --> CapAbstain["Fixed cap notice -> status='cap_exceeded'"]

    Guard -- "OK" --> Act["StepExecutor: RetrievalService.search() | MCPToolClient.call_tool() (validate + execute_with_retry) | auto_hydrate_order()"]
    Act -- "ToolError (non-validation)" --> ToolFallback["Record ok=False tool_outputs entry (allow safe fallback answer)"]
    Act -- "OK" --> RefineGate{"_should_refine() (tool_lookup or refund_workflow)?"}
    ToolFallback --> RefineGate

    RefineGate -- "Yes" --> Refine["ObservationRefiner.refine() -> NextStepDecision (call_mcp_tool / retrieve_kb / request_approval / ask_user / done)"]
    RefineGate -- "No" --> GateCheck
    Refine --> GateCheck{"not skip_planned_approvals and approval_batches?"}

    GateCheck -- "Yes" --> SetAwait["_execute_planned_approvals(): state.status='awaiting_approval' + PendingApprovalAction"]
    GateCheck -- "No" --> Synth["AnswerSynthesizer.synthesize() -> GroundedAnswerOutput + build_grounded_citations()"]
    SetAwait --> Synth

    Synth --> ReflectGate{"EvidenceReflector enabled?"}
    ReflectGate -- "No" --> Finalize
    ReflectGate -- "Yes" --> Reflect["EvidenceReflector.verify_and_revise() (<= max_reflection_revisions=2: passed | revise | should_abstain)"]
    Reflect --> Finalize["_resolve_final_status() + AnswerSynthesizer.persist_turn() -> AgentRunResult"]
```

---

## 6. Human-in-the-Loop Approval Pause / Resume (`agent/approvals/`, `app/routes/approvals.py`) — `A4`
- **Short Description (`M6` Verified):** When `AgentRuntime` produces `status="awaiting_approval"` with `PendingApprovalAction`, `app/routes/chat.py` calls `ApprovalService.create_checkpoint()`, which validates `DraftRefundArgs` via `validate_tool_arguments(..., expected_tenant_id=tenant_id)`, sets `idempotency_key=approval_id`, persists a `pending` row in `PostgresApprovalStore` (`approval_requests` table with `FORCE ROW LEVEL SECURITY` + tenant filter) or `InMemoryApprovalStore`, and returns `pending_action` (`approval_id`, `resume_endpoint="/approvals/{id}/decision"`) immediately without executing `draft_refund` (plus SSE `approval_required` when `stream=true`). `GET /approvals` (`list_pending_approvals`) exposes `ApprovalService.list_pending()` per tenant/session (used by the Small Web UI). When a reviewer posts `ApprovalDecisionRequest` (`approve` or `reject` with non-empty `reviewer_id` and `description`/`comment`) to `POST /approvals/{approval_id}/decision`, `approvals.py` enforces `resolve_tenant_context`, `verify_body_tenant`, and `enforce_tenant_rate_limit`, and `ApprovalService.decide()` calls `store.claim_pending_decision()` (`UPDATE ... WHERE tenant_id = %s AND approval_id = %s AND status IN ('pending', 'execution_failed') RETURNING *`, claiming `'executing'` on approve or `'rejected'` on reject), raising `404 ApprovalNotFoundError` for missing/cross-tenant IDs and `409 ApprovalConflictError` on duplicate/concurrent clicks. Only the single atomic winner proceeds: `"approve"` invokes `MCPToolClient.call_tool("draft_refund", idempotency_key=approval_id)` and calls `record_execution_result(..., status='approved' | 'execution_failed')`; `"reject"` skips `draft_refund`; both pin the reviewer decision, rationale, and `draft_id` (`pinned=True`) into the originating `session_id` via `SessionMemoryManager.add_message()`.
- **Verified Flow Diagram (`M6`):**

```mermaid
flowchart TD
    Pause["AgentRuntime -> PendingApprovalAction(tool='draft_refund')"] --> Create["ApprovalService.create_checkpoint(): validate DraftRefundArgs + idempotency_key=approval_id"]
    Create --> StorePending[("ApprovalStore.create_checkpoint() -> status='pending' (Postgres RLS / InMemory)")]
    StorePending --> ReturnPause["Return POST /chat status='awaiting_approval' (+ SSE event: approval_required; NO draft_refund run)"]
    ReturnPause -. "UI/Client poll" .-> ListPending["GET /approvals -> ApprovalService.list_pending(tenant_id, session_id)"]

    Reviewer["Reviewer -> POST /approvals/{approval_id}/decision (X-Tenant-ID, rate limit, decision, reviewer_id, description|comment)"] --> Claim["ApprovalService.decide(): validate non-empty reviewer/desc -> store.claim_pending_decision()"]
    Claim -- "Missing / Cross-Tenant" --> Err404["404 ApprovalNotFoundError"]
    Claim -- "Already Decided / Race Loser" --> Err409["409 ApprovalConflictError"]
    Claim -- "Atomic Winner" --> Branch{"decision?"}

    Branch -- "approve" --> CallRefund["MCPToolClient.call_tool('draft_refund', idempotency_key=approval_id) -> extract draft_id + record_execution_result()"]
    CallRefund --> PinApprove["memory_manager.add_message(..., role='assistant', pinned=True, decision='approved', draft_id, note)"]
    PinApprove --> Resp200App["200 ApprovalDecisionResponse(status='completed', draft_id)"]

    Branch -- "reject" --> PinReject["memory_manager.add_message(..., role='assistant', pinned=True, decision='rejected', note) [skip draft_refund]"]
    PinReject --> Resp200Rej["200 ApprovalDecisionResponse(status='rejected', draft_id=None)"]
```

---

## 7. Guardrails, LLM Gateway, Rate Limiting & Observability (`guardrails/`, `gateway/`, `app/rate_limit.py`) — `P2`–`P6`
- **Short Description (`M7` Verified):** Incoming FastAPI requests pass `resolve_tenant_context()` and `TenantRateLimiter.check()` (`app/rate_limit.py`, returning `429` + `Retry-After` per tenant), then `BudgetTracker.check_request_budget()` (`gateway/budgets.py`, enforcing `max_request_budget_usd`, `tenant_daily_budget_usd`, `daily_spend_cap_usd`, and optional `project_spend_hard_cap_usd` when configured, `None` by default in production). `GuardrailService.inspect_input()` (`guardrails/input.py`) blocks jailbreaks, prompt extraction, tenant bypass, and inputs `> max_input_chars`, recording `RequestTraceRecord(guardrail_triggered=True, status="guardrail_blocked")` via `_record_budget_and_trace(..., check_budget=False)` and returning `HTTP 200` (`abstained=True` in JSON & SSE without calling the LLM) while preserving benign support queries. Valid queries execute RAG or Agent generation through `LLMProviderManager` (`gateway/llm/manager.py`), where `CircuitBreaker` (`gateway/circuit_breaker.py`) tracks primary (`GoogleLLMProvider`) failures and automatically routes open-circuit or retryable-failure requests to `OllamaLLMProvider` (`gateway/llm/ollama_provider.py`, `$0.0` pricing). Responses pass `GuardrailService.inspect_output()` (`guardrails/output.py` redacting credentials and PII in-place, including SSE `token` deltas in `_stream_rag_events()`), update `BudgetTracker.check_and_record()`, and persist `RequestTraceRecord` rows into `PostgresTraceStore` (`request_traces` with RLS) or `InMemoryTraceStore`, exposed via `GET /traces` and `GET /budgets` (`TenantBudgetResponse` returning strictly `tenant_id`, `tenant_daily_usd`, and `tenant_daily_limit_usd`).
- **Verified Flow Diagram (`M7`):**

```mermaid
flowchart TD
    Req["HTTP Request (POST /chat, /ingest, /approvals/{id}/decision)"] --> Auth["resolve_tenant_context() + verify_body_tenant()"]
    Auth --> Rate{"TenantRateLimiter.check(tenant_id)"}
    Rate -- "Exceeded" --> Err429RL["429 RateLimitExceededError + Retry-After"]
    Rate -- "OK" --> PreBudget{"BudgetTracker.check_request_budget(tenant_id)"}
    PreBudget -- "Exceeded" --> Err429B["429 BudgetExceededError"]

    PreBudget -- "OK" --> InGuard{"GuardrailService.inspect_input(query)"}
    InGuard -- "Blocked (jailbreak / extraction / tenant_bypass / length)" --> RecordBlock["_record_budget_and_trace(check_budget=False) -> TraceStore.record(guardrail_triggered=True)"]
    RecordBlock --> ReturnBlock["200 ChatResponse(status='guardrail_blocked', abstained=True) / SSE token+done"]

    InGuard -- "Allowed (sanitized_text)" --> Exec["RAGChatService (mode='rag') | AgentRuntime (mode='agent')"]
    Exec --> CB{"CircuitBreaker.allow_request()?"}
    CB -- "Open / Primary Retryable Failure" --> Ollama["OllamaLLMProvider.complete()/stream() (fallback_used=True, cost=$0.0)"]
    CB -- "Closed / Half-Open OK" --> Gemini["GoogleLLMProvider.complete()/stream() -> PricingCalculator"]

    Ollama --> OutGuard["GuardrailService.inspect_output(answer / SSE delta) (redact secrets & PII in-place)"]
    Gemini --> OutGuard
    OutGuard --> PostBudget["BudgetTracker.check_and_record(tenant_id, cost_usd)"]
    PostBudget --> SaveTrace[("PostgresTraceStore / InMemoryTraceStore.record(RequestTraceRecord) -> GET /traces & GET /budgets")]
    SaveTrace --> Resp["Return ChatResponse / SSE done"]
```

---

## 8. Evaluation Harness (`eval/`) — `P1`
- **Short Description (`M8` Verified):** `load_eval_dataset()` (`eval/dataset.py`) loads `46` tagged cases from `questions.csv` across `acme`, `globex`, `initech`, and `soylent`. `LLMJudge.calibrate()` (`eval/judge.py`) calibrates `JUDGE_MODEL` (`gemini-3.1-flash-lite`) via `PromptTemplateManager.render_eval_judge_prompts()` against `build_calibration_split()` (`22` balanced human-labeled samples) using `compute_cohens_kappa()` (or resumes saved calibration from `.checkpoint.json`). `run_evaluation()` (`eval/runner.py`) then executes `3` trials per case for Version 1 (dense-only retrieval without rerank/active-version boost/guardrails/reflection) and Version 2 (hybrid RRF, local cross-encoder reranker, active-version boost, guardrails, approval gate, bounded reflection) via `_run_live_case()` (or `_simulate_dry_run_outcome()` in `--dry-run`), enforces `BudgetTracker` caps, grades every trial with 5 deterministic code graders (`eval/graders.py`) + `LLMJudge.score()`, computes 95% `wilson_interval()` and `paired_bootstrap_delta()` (`eval/stats.py`, `10,000` resamples), and writes [eval/REPORT.md](../eval/REPORT.md), `eval/results.json`, and `eval/trial_results.json`.
- **Verified Flow Diagram (`M8`):**

```mermaid
flowchart TD
    CLI["make eval / python -m eval.run_eval (--dry-run | live, --resume)"] --> Load["load_eval_dataset(): 46 tagged cases from questions.csv"]
    Load --> CalSplit["build_calibration_split(): 22 balanced human-labeled samples"]
    CalSplit --> Calibrate["LLMJudge.calibrate() (or resume from .checkpoint.json) -> compute_cohens_kappa()"]

    Calibrate --> LoopV1["Version 1 (Baseline: dense search, no rerank/guardrails/reflection) x 3 trials"]
    Calibrate --> LoopV2["Version 2 (Full Atlas: hybrid RRF, rerank, guardrails, approval gate, reflection) x 3 trials"]

    LoopV1 --> Grade["BudgetTracker.check_and_record() -> 5 Code Graders + LLMJudge.score()"]
    LoopV2 --> Grade
    Grade --> Stats["wilson_interval(95%) + paired_bootstrap_delta(V2 - V1, 10k resamples)"]
    Stats --> Output["Write eval/REPORT.md + eval/results.json + eval/trial_results.json"]
```
