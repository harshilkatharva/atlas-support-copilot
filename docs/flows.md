# Atlas Support Copilot — System & Subsystem Flows

> **Flow Governance Rule:** Per project governance, Mermaid execution diagrams are recorded **only after** the corresponding subsystem is implemented, executed, and observed at runtime. Each section below provides a concise flow description now and holds the verified Mermaid diagram slot for its milestone.

---

## 1. Overall Application Flow (Tier 1 Verified in `M4`; Full 3-Layer Agentic Flow Pending `M5`–`M7`)
- **Tier 1 Short Description (`M4` Verified):** Users interact through the Small Web UI (`GET /`, `GET /ui` serving `app/static/index.html` + `app/static/app.js`), `app/sse_client.py`, or HTTP clients (`POST /chat` JSON & SSE, `POST /ingest`, `GET /sessions/{session_id}`, `GET /healthz`, `GET /readyz`). FastAPI (`app/main.py` minimal entrypoint wiring `app/dependencies.py` and modular `app/routes/` handlers: `system.py`, `ingest.py`, `chat.py`, `sessions.py`) attaches `X-Request-ID`, validates `TenantContext` via `resolve_tenant_context()` and `verify_body_tenant()`, and delegates `/chat` to `rag/service.py` (`RAGChatService.answer()` / `stream_answer()`). `RAGChatService` loads bounded history via `SessionMemoryManager.get_context()`, runs tenant-isolated hybrid retrieval (`RetrievalService.search()`), wraps chunks in `<untrusted_source_context>` blocks (`format_untrusted_source_block()`), renders versioned Jinja2 templates via `PromptTemplateManager` (`prompts/manager.py`, `prompts/v1/`), and routes generation through `LLMProviderManager` (`gateway/llm/` with `PricingCalculator` populating `LLMUsage.cost_usd`). `answer()` passes `response_schema=GroundedAnswerOutput` (`cited_chunk_ids`, `sufficient_context`, `pin_user_message`, `pin_reason`) and resolves `citations` via `_build_grounded_citations(..., cited_chunk_ids=structured.cited_chunk_ids, allow_fallback=not abstained)`—preserving explicit partial-context `cited_chunk_ids` even when `abstained=True` (ignoring hallucinated IDs) while disabling `doc_id` / `retrieved[:3]` fallback (`citations=[]`) when `abstained=True` and `cited_chunk_ids` is empty. `stream_answer()` strips `<citations_json>` via `_split_clean_stream_text()` before yielding `event: token`, parses trailing IDs via `_extract_stream_citations_trailer()`, applies the same `_build_grounded_citations(..., allow_fallback=not abstained)` rule, emits no `event: citation`, and returns resolved `citations` inside `event: done`. Both persist turns via `SessionMemoryManager.add_turn()`.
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

- **Full 3-Layer Agentic & Guardrails Flow (`agent/`, `mcp_server/`, `guardrails/`):** *Pending `M5`–`M7` implementation and end-to-end execution verification.*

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

## 5. Agent Runtime & Reflection (`agent/`) — `A2`, `A3`, `A5`, `A7`
- **Short Description:** Emits and logs a structured `ExecutionPlan`, iterates within hard caps (`MAX_AGENT_STEPS`, `MAX_TOKENS_PER_REQUEST`, `MAX_WALL_CLOCK_SECONDS`), validates tool arguments with Pydantic v2 before execution, pauses at `APPROVAL_GATE` for `draft_refund`, and runs bounded reflection (`MAX_REFLECTION_REVISIONS`) against retrieved evidence before final output or abstention.
- **Verified Flow Diagram:** *Pending `M5`–`M6` implementation and execution verification.*

---

## 6. Human-in-the-Loop Approval Pause / Resume (`approvals`) — `A4`
- **Short Description:** Intercepts `draft_refund`, saves an `approval_requests` checkpoint + `idempotency_key` in Postgres, and immediately returns a grounded user-facing answer plus human-review notice (`status="awaiting_approval"`). On `POST /approvals/{id}/decision` (`approve` or `reject`), atomically transitions the checkpoint, executes `draft_refund` if approved, and returns **both the decision and reviewer description (`comment`) back to the originating `session_id`** (persisted in session history and returned in the API/UI response).
- **Verified Flow Diagram:** *Pending `M6` implementation and execution verification.*

---

## 7. Guardrails, LLM Gateway & Observability (`guardrails/`, `gateway/`) — `P2`–`P6`
- **Short Description:** Enforces input/output guardrails (jailbreak, PII, secrets), per-request/per-tenant/daily USD budgets, deterministic caching, timeouts with jittered retries, a circuit breaker routing failed Gemini generation calls to local `Ollama`, and `structlog` + `request_traces` correlation via `request_id`.
- **Verified Flow Diagram:** *Pending `M7` implementation and execution verification.*

---

## 8. Evaluation Harness (`eval/`) — `P1`
- **Short Description:** Executes `>= 45` tagged cases across 3 trials for Version 1 (baseline) and Version 2 (full Atlas), grading with 5 deterministic code graders and a calibrated LLM judge (`JUDGE_MODEL=gemini-3.1-flash-lite`), and computes 95% Wilson & paired bootstrap confidence intervals into `eval/REPORT.md`.
- **Verified Flow Diagram:** *Pending `M8` implementation and execution verification.*
