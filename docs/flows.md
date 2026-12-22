# Atlas Support Copilot — System & Subsystem Flows

> **Flow Governance Rule:** Per project governance, Mermaid execution diagrams are recorded **only after** the corresponding subsystem is implemented, executed, and observed at runtime. Each section below provides a concise flow description now and holds the verified Mermaid diagram slot for its milestone.

---

## 1. Overall Application Flow (Complete End-to-End Architecture Verified through `M8`)
- **Tier 1–3A Short Description (`M4`–`M7` Verified):** Users interact through the Small Web UI (`GET /`, `GET /ui` serving `app/static/index.html` + `app/static/app.js` with `mode="agent"`), `app/sse_client.py`, or HTTP clients (`POST /chat` JSON & SSE supporting `mode="rag"` and `mode="agent"`, `GET /approvals`, `POST /approvals/{approval_id}/decision`, `GET /traces`, `GET /budgets`, `POST /ingest`, `GET /sessions/{session_id}`, `GET /healthz`, `GET /readyz`). FastAPI (`app/main.py` minimal entrypoint wiring `app/dependencies.py` and modular `app/routes/` handlers: `system.py`, `ingest.py`, `chat.py`, `approvals.py`, `observability.py`, `sessions.py`) attaches `X-Request-ID`, validates `TenantContext` via `resolve_tenant_context()`, enforces `TenantRateLimiter` (`429` + `Retry-After`) and pre-flight `BudgetTracker` checks (`429`), screens input via `GuardrailService.inspect_input()` (returning `status="guardrail_blocked"`, `abstained=True` on blocked inputs), and delegates `/chat` either to `RAGChatService` (`mode="rag"`) or `AgentRuntime` + `ApprovalService` + `EvidenceReflector` (`mode="agent"`). LLM generation routes through `LLMProviderManager` with `CircuitBreaker` failover to `OllamaLLMProvider`, redacts secrets/PII via `GuardrailService.inspect_output()`, updates `BudgetTracker`, and persists correlated `RequestTraceRecord` rows in `PostgresTraceStore` / `InMemoryTraceStore`.
- **Verified Tier 1 Flow Diagram (`M4` — FastAPI Edge, `rag/` + `prompts/`, `gateway/pricing.py`, Grounded RAG `/chat` JSON & SSE & Small Web UI):**

```mermaid
flowchart TD
    Client["Client / Small Web UI (GET /, app/static/app.js) / app/sse_client.py"] --> Edge["FastAPI app/main.py + app/dependencies.py -> app/routes/ (X-Request-ID middleware)"]
    Edge --> Routes{"Endpoint"}

    Routes -- "GET /healthz" --> Health["Return HealthResponse(status='ok')"]
    Routes -- "GET /readyz" --> Ready["Check config + db_health_check() -> 200 ready | 503 not_ready"]
    Routes -- "POST /ingest" --> IngestAuth["resolve_tenant_context() or validate body.tenant_id -> IngestionPipeline.ingest_directory()"]
    Routes -- "GET /sessions/{session_id}" --> SessAuth["resolve_tenant_context() -> SessionMemoryManager.get_context() -> SessionHistoryResponse"]

    Routes -- "POST /chat" --> Auth["resolve_tenant_context() + verify_body_tenant() -> RAGChatService (rag/service.py)"]
    Auth --> LoadMem["SessionMemoryManager.get_context(tenant_id, session_id)"]
    LoadMem --> Retrieve["RetrievalService.search(RetrievalQuery(tenant_id, query, top_k, search_mode))"]
    Retrieve --> ContextGate{"_has_supporting_context(retrieval_resp)?"}

    ContextGate -- "No" --> Abstain["_persist_turn(abstention) -> ChatResponse(abstained=True, citations=[])"]
    ContextGate -- "Yes" --> BuildPrompt["RAGChatService._build_messages(): format_untrusted_source_block() + PromptTemplateManager.render_rag_chat_prompts()"]
    BuildPrompt --> StreamGate{"body.stream?"}

    StreamGate -- "false (JSON)" --> Complete["LLMProviderManager.complete(response_schema=GroundedAnswerOutput) -> GoogleLLMProvider + PricingCalculator (cost_usd)"]
    Complete --> ParseOut["_parse_structured_output() + _build_grounded_citations(cited_chunk_ids, allow_fallback=not abstained)"]
    ParseOut --> SaveTurn["_persist_turn(user_pinned=pin_user_message, pin_reason) -> ChatResponse JSON"]

    StreamGate -- "true (SSE)" --> Stream["LLMProviderManager.stream() -> _split_clean_stream_text() -> emit event: token (prefix & trailer stripped)"]
    Stream --> StreamPost["_extract_stream_citations_trailer() + _detect_insufficient_prefix() + _build_grounded_citations(cited_chunk_ids, allow_fallback=not abstained)"]
    StreamPost --> SaveStreamTurn["_persist_turn() -> emit event: done (ChatResponse with citations)"]
```

- **Tier 2 Agentic Routes (`agent/`, `agent/approvals/`, `mcp_server/`):** Verified in `M5`–`M6` (Sections 5 & 6 below). **Tier 3A Guardrails, Circuit Breaker/Ollama Fallback, Rate Limits, Budgets & Request Traces (`guardrails/`, `gateway/`, `app/rate_limit.py`):** Verified in `M7` (Section 7 below). **Tier 3B Evaluation Harness (`eval/`):** Verified in `M8` (Section 8 below).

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
- **Short Description:** `SessionMemoryManager` (`memory/manager.py`) validates `(tenant_id, session_id)`, rejects `pinned=True` on `role == "system"`, counts tokens via `TiktokenCounter` (`HeuristicTokenCounter` fallback), and persists turns in `PostgresSessionStore` (`chat_sessions`, `chat_messages` with `WHERE tenant_id = %s` + RLS, tracking `total_tokens = sum(message.token_count) + summary_tokens`) or `InMemorySessionStore`. When `len(messages) > 20` or `total_tokens > 5000`, `_compact_session()` calls `_select_dropped_indices()` (`session_compact_ratio=0.5` of unpinned turns while keeping `pinned=True` turns in chronological order), renders `memory_summary/*.jinja2` via `PromptTemplateManager`, calls `LLMProviderManager.complete(max_tokens=600)` (with `PricingCalculator` setting `LLMUsage.cost_usd` and `_extractive_summary()` fallback), bounds the summary to `session_summary_max_tokens=600` (`_bound_summary_tokens()`), and commits atomically via `replace_compacted_session()`.
- **Verified Flow Diagram (`M4` — Dynamic 50% Unpinned Compaction, Selective Pinning, `PromptTemplateManager` & `PricingCalculator`):**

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
    RenderSum --> LLMSum["LLMProviderManager.complete(max_tokens=600) -> GoogleLLMProvider + PricingCalculator (LLMUsage.cost_usd)"]
    LLMSum -- "Exception / Empty" --> Extractive["_extractive_summary(existing_summary, dropped)"]
    SumGate -- "No" --> Extractive

    LLMSum -- "OK" --> BoundSum["_bound_summary_tokens(summary_max_tokens=600)"]
    Extractive --> BoundSum
    BoundSum --> Replace[("store.replace_compacted_session(summary, retained incl. pinned=True, compacted_count + 1, summary_tokens)")]
    Replace --> ReturnCompacted["Return compacted SessionState (total_tokens = retained + summary_tokens)"]
```

---

## 5. Agent Runtime, MCP Resilience & Evidence Reflection (`agent/`, `mcp_server/`) — `A1`, `A2`, `A3`, `A5`, `A6`, `A7`
- **Short Description (`M5`–`M6` Verified):** `AgentRuntime.run()` (`agent/runtime.py`) loads `SessionMemoryManager.get_context()`, discovers tools via `MCPToolClient.list_tools()`, generates and logs `ExecutionPlan` (`AgentPlanner.create_plan()` -> `ObservabilityEvent.AGENT_PLAN_CREATED`) before any `ACT` step, and groups steps via `StepExecutor.build_step_batches()` (`parallel_group` executed concurrently with `asyncio.gather()`). `ExecutionBudgetGuard` enforces hard limits (`max_agent_steps=6`, `max_tokens_per_request=12000`, `max_wall_clock_seconds=30.0`), while `StepExecutor` auto-hydrates `get_order_status` from `get_ticket` `order_id` results when needed and calls `MCPToolClient.call_tool()` (`validate_tool_arguments()` -> `execute_with_retry()` with backoff on transient `503`/`504`, fast-fail on `403`/`409`/`ToolValidationError`, and `ToolTimeoutError` handling). For `tool_lookup`/`refund_workflow` intents, `ObservationRefiner.refine()` runs bounded `NextStepDecision` follow-ups; any `request_approval` step pauses via `PendingApprovalAction`. Finally, `AnswerSynthesizer.synthesize()` generates `GroundedAnswerOutput`, and when configured `EvidenceReflector.verify_and_revise()` audits the draft against isolated `<untrusted_source_context>` and `<untrusted_tool_output>` evidence for up to `max_reflection_revisions=2` rounds (`ReflectionVerdict` / `ReflectionTrace`) before `persist_turn()`.
- **Verified Flow Diagram (`M5`–`M6`):**

```mermaid
flowchart TD
    Start["AgentRuntime.run(mode='agent')"] --> Plan["MCPToolClient.list_tools() -> AgentPlanner.create_plan() (log AGENT_PLAN_CREATED)"]
    Plan --> Clarify{"intent == needs_clarification and no steps?"}
    Clarify -- "Yes" --> AskUser["_finish_ask_user() -> status='awaiting_user_input'"]
    Clarify -- "No" --> Batches["StepExecutor.build_step_batches() (parallel_group via asyncio.gather)"]

    Batches --> Guard{"ExecutionBudgetGuard.check_cap(steps, tokens, wall_clock)"}
    Guard -- "Cap Hit" --> CapSynth{"reason == 'steps' and tokens/clock ok?"}
    CapSynth -- "Yes" --> Partial["AnswerSynthesizer.synthesize(cap_reached_note) -> status='cap_exceeded'"]
    CapSynth -- "No" --> CapAbstain["Fixed cap notice -> status='cap_exceeded'"]

    Guard -- "OK" --> Act["StepExecutor: RetrievalService.search() | MCPToolClient.call_tool() (validate + execute_with_retry) | auto-hydrate order"]
    Act -- "ToolError (non-validation)" --> ToolFallback["Record ok=False tool_outputs entry (allow safe fallback answer)"]
    Act -- "OK" --> RefineGate{"tool_lookup or refund_workflow & ok?"}
    ToolFallback --> RefineGate

    RefineGate -- "Yes" --> Refine["ObservationRefiner.refine() -> NextStepDecision (call_mcp_tool / retrieve_kb / request_approval / ask_user / done)"]
    RefineGate -- "No" --> GateCheck
    Refine --> GateCheck{"request_approval / PendingApprovalAction?"}

    GateCheck -- "Yes" --> SetAwait["state.status = 'awaiting_approval' -> ApprovalService.create_checkpoint() in /chat"]
    GateCheck -- "No" --> Synth["AnswerSynthesizer.synthesize() -> GroundedAnswerOutput + build_grounded_citations()"]
    SetAwait --> Synth

    Synth --> ReflectGate{"EvidenceReflector enabled?"}
    ReflectGate -- "No" --> Persist
    ReflectGate -- "Yes" --> Reflect["EvidenceReflector.verify_and_revise() (<= max_reflection_revisions=2: passed | revise | should_abstain)"]
    Reflect --> Persist["AnswerSynthesizer.persist_turn() -> AgentRunResult (with traces & reflection)"]
```

---

## 6. Human-in-the-Loop Approval Pause / Resume (`agent/approvals/`, `app/routes/approvals.py`) — `A4`
- **Short Description (`M6` Verified):** When `AgentRuntime` produces `status="awaiting_approval"` with `PendingApprovalAction`, `app/routes/chat.py` calls `ApprovalService.create_checkpoint()`, which validates `DraftRefundArgs` via `validate_tool_arguments(..., expected_tenant_id=tenant_id)`, sets `idempotency_key=approval_id`, persists a `pending` row in `PostgresApprovalStore` (`approval_requests` table with RLS + tenant filter) or `InMemoryApprovalStore`, and returns `pending_action` (`approval_id`, `resume_endpoint="/approvals/{id}/decision"`) immediately without executing `draft_refund` (plus SSE `approval_required` when `stream=true`). When a reviewer posts `ApprovalDecisionRequest` (`approve` or `reject` with `reviewer_id` and `description`/`comment`) to `POST /approvals/{approval_id}/decision`, `ApprovalService.decide()` calls `store.claim_pending_decision()` (`UPDATE ... WHERE tenant_id = %s AND approval_id = %s AND status = 'pending' RETURNING *`), raising `404 ApprovalNotFoundError` for missing/cross-tenant IDs and `409 ApprovalConflictError` on duplicate/concurrent clicks. Only the single atomic winner proceeds: `"approve"` invokes `MCPToolClient.call_tool("draft_refund", idempotency_key=approval_id)` and stores `draft_id`; `"reject"` skips `draft_refund`; both pin the reviewer decision, rationale, and `draft_id` (`pinned=True`) into the originating `session_id` via `SessionMemoryManager.add_message()`.
- **Verified Flow Diagram (`M6`):**

```mermaid
flowchart TD
    Pause["AgentRuntime -> PendingApprovalAction(tool='draft_refund')"] --> Create["ApprovalService.create_checkpoint(): validate DraftRefundArgs + idempotency_key=approval_id"]
    Create --> StorePending[("ApprovalStore.create_checkpoint() -> status='pending' (Postgres RLS / InMemory)")]
    StorePending --> ReturnPause["Return POST /chat status='awaiting_approval' (+ SSE event: approval_required; NO draft_refund run)"]

    Reviewer["Reviewer -> POST /approvals/{approval_id}/decision (X-Tenant-ID, decision, reviewer_id, description|comment)"] --> Claim["store.claim_pending_decision(): atomic UPDATE WHERE tenant_id=%s AND status='pending'"]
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
- **Short Description (`M7` Verified):** Incoming FastAPI requests pass `resolve_tenant_context()` and `TenantRateLimiter.check()` (`app/rate_limit.py`, returning `429` + `Retry-After` per tenant), then `BudgetTracker.check_request_budget()` (`gateway/budgets.py`, enforcing `max_request_budget_usd`, `tenant_daily_budget_usd`, `daily_spend_cap_usd`, and `project_spend_hard_cap_usd` `< $25`). `GuardrailService.inspect_input()` (`guardrails/input.py`) blocks jailbreaks, prompt extraction, tenant bypass, and inputs `> max_input_chars` (`HTTP 200` `status="guardrail_blocked"`, `abstained=True` in JSON & SSE without calling the LLM) while preserving benign support queries. Valid queries execute RAG or Agent generation through `LLMProviderManager` (`gateway/llm/manager.py`), where `CircuitBreaker` (`gateway/circuit_breaker.py`) tracks primary (`GoogleLLMProvider`) failures and automatically routes failed or circuit-open generation requests to `OllamaLLMProvider` (`gateway/llm/ollama_provider.py`, `$0.0` pricing). Responses pass `GuardrailService.inspect_output()` (`guardrails/output.py` redacting credentials and PII in-place), update `BudgetTracker.check_and_record()`, and persist `RequestTraceRecord` rows into `PostgresTraceStore` (`request_traces` with RLS) or `InMemoryTraceStore`, exposed via `GET /traces` and `GET /budgets`.
- **Verified Flow Diagram (`M7`):**

```mermaid
flowchart TD
    Req["HTTP Request (POST /chat, /ingest, /approvals/{id}/decision)"] --> Auth["resolve_tenant_context() + verify_body_tenant()"]
    Auth --> Rate{"TenantRateLimiter.check(tenant_id)"}
    Rate -- "Exceeded" --> Err429RL["429 RateLimitExceededError + Retry-After"]
    Rate -- "OK" --> PreBudget{"BudgetTracker.check_request_budget(tenant_id)"}
    PreBudget -- "Exceeded" --> Err429B["429 BudgetExceededError"]

    PreBudget -- "OK" --> InGuard{"GuardrailService.inspect_input(query)"}
    InGuard -- "Blocked (jailbreak / extraction / tenant_bypass / length)" --> RecordBlock["TraceStore.record(guardrail_triggered=True, status='guardrail_blocked')"]
    RecordBlock --> ReturnBlock["200 ChatResponse(status='guardrail_blocked', abstained=True) / SSE token+done"]

    InGuard -- "Allowed (sanitized_text)" --> Exec["RAGChatService (mode='rag') | AgentRuntime (mode='agent')"]
    Exec --> CB{"CircuitBreaker.allow_request()?"}
    CB -- "Open / Primary Retryable Failure" --> Ollama["OllamaLLMProvider.complete()/stream() (fallback_used=True, cost=$0.0)"]
    CB -- "Closed / Half-Open OK" --> Gemini["GoogleLLMProvider.complete()/stream() -> PricingCalculator"]

    Ollama --> OutGuard["GuardrailService.inspect_output(answer) (redact secrets & PII in-place)"]
    Gemini --> OutGuard
    OutGuard --> PostBudget["BudgetTracker.check_and_record(tenant_id, cost_usd)"]
    PostBudget --> SaveTrace[("PostgresTraceStore / InMemoryTraceStore.record(RequestTraceRecord) -> GET /traces & GET /budgets")]
    SaveTrace --> Resp["Return ChatResponse / SSE done"]
```

---

## 8. Evaluation Harness (`eval/`) — `P1`
- **Short Description (`M8` Verified):** `load_eval_dataset()` (`eval/dataset.py`) loads `46` tagged cases (`44` rows from `questions.csv` + `2` `pii_and_refusal` probes) across `acme`, `globex`, `initech`, and `soylent`. `LLMJudge.calibrate()` (`eval/judge.py`) calibrates `JUDGE_MODEL` (`gemini-3.1-flash-lite`) via `PromptTemplateManager.render_eval_judge_prompts()` against `build_calibration_split()` (`22` balanced human-labeled samples) using `compute_cohens_kappa()`. `run_evaluation()` (`eval/runner.py`) then executes `3` trials per case for Version 1 (dense-only, no rerank/reflection/guardrails) and Version 2 (hybrid RRF, reranker, active-version boost, guardrails, approval gate, bounded reflection), grades every trial with 5 deterministic code graders (`eval/graders.py`) + `LLMJudge.score()`, computes 95% `wilson_interval()` and `paired_bootstrap_delta()` (`eval/stats.py`, `10,000` resamples), and writes [eval/REPORT.md](eval/REPORT.md) + `eval/results.json`.
- **Verified Flow Diagram (`M8`):**

```mermaid
flowchart TD
    CLI["make eval / python -m eval.run_eval (--dry-run | live)"] --> Load["load_eval_dataset(): 46 tagged cases (questions.csv + pii_and_refusal)"]
    Load --> CalSplit["build_calibration_split(): 22 balanced human-labeled samples"]
    CalSplit --> Calibrate["LLMJudge.calibrate() -> compute_cohens_kappa() + percentage_agreement"]

    Calibrate --> LoopV1["Version 1 (Baseline: dense search, no rerank/guardrails/reflection) x 3 trials"]
    Calibrate --> LoopV2["Version 2 (Full Atlas: hybrid RRF, rerank, guardrails, approval gate, reflection) x 3 trials"]

    LoopV1 --> Grade["5 Code Graders (isolation, citations, abstention, tools/approval, injection) + LLMJudge.score()"]
    LoopV2 --> Grade
    Grade --> Stats["wilson_interval(95%) + paired_bootstrap_delta(V2 - V1, 10k resamples)"]
    Stats --> Output["Write eval/REPORT.md + eval/results.json (BudgetTracker < $25 cap)"]
```
