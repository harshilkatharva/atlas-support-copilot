# Atlas Support Copilot — System & Subsystem Flows

> **Flow Governance Rule:** Per project governance, Mermaid execution diagrams are recorded **only after** the corresponding subsystem is implemented, executed, and observed at runtime. Each section below provides a concise flow description now and holds the verified Mermaid diagram slot for its milestone.

---

## 1. Overall Application Flow (3 Layers + Small Web UI)
- **Short Description:** Users interact through the Tier 1 Small Web UI (`GET /`) or API clients (`POST /chat` JSON/SSE). FastAPI (`app/`) resolves `TenantContext`, enforces per-tenant rate limits, loads bounded session memory (`20` msgs / `5,000` tokens), and runs input guardrails (`guardrails/`). The plain Python agent state machine (`agent/`) plans and executes retrieval (`retrieval/`), read/write MCP tools (`mcp_server/` -> `mock_api/`), HITL approval checkpoints, and evidence reflection—routing all model calls exclusively through `gateway/` (`gemini-flash-lite-3.5` default, `Ollama` chat fallback).
- **Verified Flow Diagram:** *Pending `M4`–`M7` end-to-end execution verification.*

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

## 4. Session Memory Compaction (`app/`, `gateway/`) — `C6`
- **Short Description:** Tracks per-`(tenant_id, session_id)` message count and token usage. When history reaches **`20` messages OR `5,000` tokens**, the oldest messages spanning the first half of the token window (`~2,500` tokens, or oldest half of turns if message-count triggered) are summarized via `gateway/` into `session_summary` and truncated from active history.
- **Verified Flow Diagram:** *Pending `M4` implementation and execution verification.*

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
- **Short Description:** Executes `>= 45` tagged cases across 3 trials for Version 1 (baseline) and Version 2 (full Atlas), grading with 5 deterministic code graders and a calibrated LLM judge (`JUDGE_MODEL=gemini-flash-lite-3.1`), and computes 95% Wilson & paired bootstrap confidence intervals into `eval/REPORT.md`.
- **Verified Flow Diagram:** *Pending `M8` implementation and execution verification.*
