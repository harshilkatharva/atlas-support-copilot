# Atlas Support Copilot — System Design Document

**Version:** 1.0 (Architecture & Contracts Baseline)  
**Target Stack:** Python 3.12+, FastAPI, Pydantic v2, Jinja2 (`prompts/`), PostgreSQL 16 + `pgvector`, Docling (`ingest/`), `sentence-transformers` (`retrieval/`), Official `mcp` Python SDK (`mcp_server/`), `google-genai` + `Ollama` fallback (`gateway/`), Docker Compose.

---

## 1. System Overview & 3-Layer Architecture

**Atlas** is a multi-tenant SaaS support copilot for Northwind Cloud (4 starter tenants: `acme`, `globex`, `initech`, `soylent`; designed for ~40 business tenants). It answers customer questions from tenant-scoped knowledge bases with verifiable citations, executes read-only lookups and human-approved actions via MCP tools, enforces strict tenant isolation and security guardrails, and logs full cost/latency traces per `request_id`.

All model calls pass exclusively through **`gateway/`** (`LLMProviderManager` and `EmbeddingProviderManager`). No component outside `gateway/` communicates directly with Gemini or Ollama. All model names live in `.env` / environment configuration—never hardcoded in Python.

### 1.1 Overall Application Flow (Verified End-to-End through `M8`)

> **Flow Governance Rule:** Execution flow diagrams are recorded only after each subsystem is implemented and executed. All end-to-end and subsystem flows (`M3`–`M8`) are verified in [docs/flows.md](flows.md).

**3-Layer Component Boundaries:**

- **Layer 1 (`app/`, `guardrails/`):** FastAPI HTTP/SSE edge (`app/main.py` minimal entrypoint + `app/dependencies.py` + `app/routes/` routers `{system, ingest, chat, approvals, observability, sessions}.py` serving `GET /` Small Web UI [Tier 1 Bonus], `POST /chat` [`mode="rag"` | `"agent"`], `POST /ingest`, `GET /approvals`, `POST /approvals/{approval_id}/decision`, `GET /traces`, `GET /budgets`, `GET /healthz`, `GET /readyz`, `GET /sessions/{session_id}`), authentication & `TenantContext`, per-tenant token-bucket rate limit (`app/rate_limit.py` `TenantRateLimiter`), bounded session memory (`SESSION_MAX_MESSAGES=20` or `SESSION_MAX_TOKENS=5000` including `summary` tokens; compacting `SESSION_COMPACT_RATIO=0.5` of unpinned turns within `SESSION_SUMMARY_MAX_TOKENS=600` while preserving `pinned=True` goals/approvals), and input/output guardrails (`GuardrailService`).
- **Layer 2 (`rag/`, `agent/`):** Standalone grounded RAG orchestration package (`rag/service.py`, `rag/models.py` with `GroundedAnswerOutput.cited_chunk_ids` and `pin_user_message`, clean customer prose free of inline chunk/doc tags, `_build_grounded_citations(..., allow_fallback=not abstained)` preserving explicit partial-context `cited_chunk_ids` while returning `[]` on abstention with empty `cited_chunk_ids`, and SSE `<citations_json>` trailer stripping delivering `citations` inside `event: done`) + plain Python `asyncio` state machine (`agent/`, `Pydantic v2`) controlling planning, step/token/wall-clock caps, human-approval pause/resume, and bounded evidence reflection.
- **Layer 3 (`core/`, `memory/`, `prompts/`, `ingest/`, `retrieval/`, `mcp_server/`, `gateway/`, `mock_api/`):** Centralized `.env` configuration (`core/config.py`), standalone conversation/agent memory package (`memory/`), versioned Jinja2 prompt registry (`prompts/manager.py`, `prompts/v1/` via `PROMPT_VERSION=v1`), Postgres 16 + `pgvector` + `tsvector` storage/retrieval, MCP tool server over `mock_api`, and single `gateway/` choke point (including `gateway/pricing.py` `PricingCalculator` + `LLMUsage.cost_usd`, Google Gemini, and local Ollama chat fallback).

_(Separate flows, diagram slots, and concise step descriptions live in [docs/flows.md](flows.md).)_

### 1.2 Why This Component Split?

- **Layer 1 (`app/`, `guardrails/`):** Isolates HTTP/SSE transport, authentication, `TenantContext` resolution, per-tenant rate limiting, session memory pinning/compaction, and input/output guardrails from reasoning.
- **Layer 2 (`rag/`, `agent/`):** Separates standalone grounded RAG orchestration (`rag/service.py`, `rag/models.py`) and the pure Python `asyncio` agent state machine (`agent/`) from transport routes so RAG and agentic flows are cleanly reusable across API, SSE, and evaluation harnesses ([ADR-003](adr/003-plain-python-agent-state-machine.md)).
- **Layer 3 (`core/`, `memory/`, `prompts/`, `ingest/`, `retrieval/`, `mcp_server/`, `gateway/`):** Separates centralized config, bounded/episodic memory (`memory/`), versioned Jinja2 prompt templates (`prompts/`), storage/search, external tool execution behind MCP, and model provider/pricing management (`gateway/pricing.py`) so each backend scales, caches, and fails independently.

---

## 2. Section-Wise Subsystem Scope & Contracts

> **Note:** Reality-verified Mermaid flow diagrams (`2.1`–`2.6`) are maintained in [docs/flows.md](flows.md).

### 2.1 Ingestion Pipeline (`ingest/`) — `C2`

- **Libraries:** `docling` (`DocumentConverter`, `HybridChunker`), `docling-core` (`OpenAITokenizer`), `pymupdf`, `pyyaml`, `tiktoken`, `psycopg` + `pgvector`.
- **Target Scope:** `ingest/parser.py` parses both `.md` (YAML frontmatter + HTML-comment preservation) and `.pdf` documents via **Docling** (`DocumentConverter` for layout/table/OCR extraction) plus `pymupdf` metadata lookup and Northwind page-banner/page-1 metadata stripping, normalizes metadata (`tenant`, `doc_id`, `title`, `doc_type`, `version`, `effective_date`, `status`, `supersedes`), chunks via **Docling** `HybridChunker` (`ingest/chunker.py`) with `tiktoken` token bounds and `[title > section | version | effective_date | status]` breadcrumbs, embeds via the modular `gateway/embedding/` subpackage (`EmbeddingProvider`, `GoogleEmbeddingProvider`, `EmbeddingProviderManager` / `EmbeddingService` alias — Gemini `EMBEDDING_MODEL` only), and upserts idempotently into Postgres ([ADR-001](adr/001-parsing-chunking-and-kb-versioning.md)).
- **Reality Flow Diagram:** Verified in `M3` — see [docs/flows.md](flows.md#2-ingestion-pipeline-ingest--c2).

### 2.2 Retrieval & Sanitization (`retrieval/`) — `C3`, `C4`, `P3`

- **Libraries:** `psycopg` (async), `pgvector`, `sentence-transformers` (`cross-encoder/ms-marco-MiniLM-L-6-v2` default via `RerankerProtocol`).
- **Target Scope:** Mandatory SQL `WHERE tenant_id = :tenant_id` (plus RLS) before ranking; hybrid pgvector cosine + Postgres `tsvector` GIN fused via RRF with active-version precedence; reranking; untrusted-content sanitization against indirect prompt injection (`sanitize_chunk_text`, `format_untrusted_source_block`).
- **Reality Flow Diagram:** Verified in `M3` — see [docs/flows.md](flows.md#3-retrieval--sanitization-retrieval--c3-c4-p3).

### 2.3 Agent Runtime & Reflection (`agent/`) — `A2`, `A3`, `A5`, `A7`

- **Libraries:** Python 3.12+ `asyncio`, `Pydantic v2`.
- **Target Scope:** Logged `ExecutionPlan` (`A3`), bounded execution loop (`MAX_AGENT_STEPS`, `MAX_TOKENS_PER_REQUEST`, `MAX_WALL_CLOCK_SECONDS`), Pydantic v2 tool argument validation (`A7`), bounded evidence reflection (`A5`), and explicit abstention when unsupported (`C5`).
- **Reality Flow Diagram:** Verified in `M5`–`M6` — see [docs/flows.md](flows.md#5-agent-runtime-mcp-resilience--evidence-reflection-agent-mcp_server--a1-a2-a3-a5-a6-a7).

### 2.4 Human Approval Pause / Resume (`agent/approvals/`, `app/routes/approvals.py`) — `A4`

- **Target Scope:** Intercept state-changing tool calls (`draft_refund`) prior to MCP execution, persist checkpoint + `idempotency_key` in Postgres `approval_requests`, return a helpful user-facing `answer` summarizing verified findings + explicit human-review status (`awaiting_approval`, `approval_id`), expose pending checkpoints via `GET /approvals`, and resume atomically via `POST /approvals/{approval_id}/decision`. On both `approve` and `reject`, pin the human **decision (`approved` | `rejected`), reviewer ID, `draft_id`, and description** (`pinned=True`) back to the originating `session_id` and return `ApprovalDecisionResponse`.
- **Reality Flow Diagram:** Verified in `M6` — see [docs/flows.md](flows.md#6-human-in-the-loop-approval-pause--resume-agentapprovals-approutesapprovalspy--a4).

### 2.5 Guardrails, LLM Gateway & Observability (`guardrails/`, `gateway/`) — `P2`–`P6`

- **Libraries:** `google-genai`, `httpx` (Ollama + `mock_api`), `structlog`, Postgres `request_traces`.
- **Target Scope:** Single `gateway/` choke point with `gateway/pricing.py` (`PricingCalculator` populating `LLMUsage.cost_usd`), per-request/tenant-daily/global-daily/project USD budgets (`BudgetTracker`), deterministic caching, timeouts + jittered retries + `CircuitBreaker` with `OllamaLLMProvider` local chat fallback, `GuardrailService` input/output checks, and `request_id`-linked logs/traces (`PostgresTraceStore` / `InMemoryTraceStore`, `GET /traces`, `GET /budgets`).
- **Reality Flow Diagram:** Verified in `M7` — see [docs/flows.md](flows.md#7-guardrails-llm-gateway-rate-limiting--observability-guardrails-gateway-apprate_limitpy--p2p6).

### 2.6 Evaluation Harness (`eval/`) — `P1`

- **Libraries:** `pytest` / standalone `eval/run_eval.py`, `numpy`, `scipy`.
- **Target Scope:** `46` tagged cases (`questions.csv`) × 3 trials × 2 versions (`V1` vs `V2`), 5 deterministic code graders + 1 human-calibrated LLM judge (`22`-sample calibration split), 95% Wilson & paired bootstrap confidence intervals, written to `eval/REPORT.md`, `eval/results.json`, and `eval/trial_results.json`.
- **Reality Flow Diagram:** Verified in `M8` — see [docs/flows.md](flows.md#8-evaluation-harness-eval--p1).

---

## 3. Shared Data & API Contracts (Starter Bundle & Runtime)

1. **API & Tier 1 Small Web UI Endpoints (`app/`):**
   - `GET /` (or `/ui`): Lightweight vanilla HTML/JS support UI ([ADR-008](adr/008-small-web-ui.md)) supporting tenant switching, SSE streaming chat, citations, session history, and HITL approve/reject controls.
   - `GET /healthz`: Liveness (`200 OK`).
   - `GET /readyz`: Checks Postgres + `pgvector`, MCP reachability, and config (`200` | `503`).
   - `POST /ingest`: `{ "tenant_id": "acme" | "all", "path": "kb" }` -> `{ "documents_processed", "chunks_created", "skipped", "warnings" }`.
   - `POST /chat`: `{ "tenant_id", "session_id", "query", "mode": "rag"|"agent", "stream": false }` -> JSON or SSE (`token`, `plan`, `tool_call`, `approval_required`, `done`, `error`; resolved `citations` with `chunk_id` are returned inside the final `done` payload rather than separate `citation` events).
   - `GET /approvals`: `?session_id=...` -> `{ "tenant_id", "approvals": [...] }`
   - `POST /approvals/{approval_id}/decision`: `{ "tenant_id", "decision": "approve"|"reject", "reviewer_id", "description" }` -> `{ "approval_id", "tenant_id", "session_id", "status", "decision", "reviewer_id", "description", "draft_id", "tool_output", "decided_at" }` (also persisted as `pinned=True` into `session_id` history).
   - `GET /traces` & `GET /budgets`: tenant-scoped execution trace records and per-tenant daily USD budget status (`tenant_id`, `tenant_daily_usd`, `tenant_daily_limit_usd`, omitting platform-wide totals).
2. **Starter Knowledge Base (`kb/<tenant>/*.md|pdf`):**
   - ~60 docs across `acme`, `globex`, `initech`, `soylent` covering `refund_policy`, `sla_terms`, `runbook`, `faq`, `release_notes`.
   - Intentional traps: superseded `v1.0` policies vs active `v2.0` policies, overlapping docs, messy multi-column/header-footer PDFs, embedded prompt-injection document, and unanswerable topics.
3. **`mock_api/` (`tickets.json`, `orders.json`) & MCP Tools (`mcp_server/`):**
   - `GET /tickets/{ticket_id}`, `GET /orders/{order_id}`, `POST /refunds/draft` — all enforce `X-Tenant-ID` / `tenant_id` ownership (`404`/`403` on cross-tenant access).
   - Fault-injection via headers (`X-Inject-Delay-Ms`, `X-Inject-Status`) and `POST /_faults` for deterministic `A6` and `P5` testing.
4. **Configuration (`core/config.py`, `.env.example`):**
   - Settings are loaded from `.env` via `core.config.Settings` (`pydantic-settings`).
   - `LLM_PROVIDER=gemini`, `CHAT_MODEL=gemini-3.5-flash-lite`, `JUDGE_MODEL=gemini-3.1-flash-lite`, `EMBEDDING_MODEL=gemini-embedding-001`
   - `FALLBACK_PROVIDER=ollama`, `FALLBACK_BASE_URL=http://ollama:11434/v1`, `FALLBACK_MODEL=qwen2.5:3b`
   - `RERANKER_PROVIDER=local`, `RERANKER_MODEL=cross-encoder/ms-marco-MiniLM-L-6-v2`
   - `SESSION_MAX_MESSAGES=20`, `SESSION_MAX_TOKENS=5000`, `SESSION_COMPACT_RATIO=0.5`, `SESSION_SUMMARY_MAX_TOKENS=600`, `PROMPT_VERSION=v1`, `REFERENCE_UTC_DATE` (empty = live UTC date; Docker/eval default `2026-12-09` for starter fixture date reproducibility)
   - `DATABASE_URL` (least-privilege runtime role, e.g., `atlas_app` in Compose), `DATABASE_ADMIN_URL` (privileged schema DDL role for app lifespan + `ingest.cli`), `INGEST_KB_ROOT=kb`, `INGEST_ADMIN_API_KEY`
   - `MAX_AGENT_STEPS=6`, `MAX_TOKENS_PER_REQUEST=12000`, `MAX_WALL_CLOCK_SECONDS=30`, `MAX_REQUEST_BUDGET_USD=0.05`, `DAILY_SPEND_CAP_USD=5.00`, `TENANT_RPM_LIMIT=60`

---

## 4. Key Trade-Offs Summary

| Choice                           | Chosen Approach                                                                           | Trade-Off Accepted                                                                                                                                                                                                                                                                                                  |
| -------------------------------- | ----------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Ingestion vs. Agent**          | Docling (`DocumentConverter` + `HybridChunker`) for `ingest/` + plain Python for `agent/` | Gains unified layout-aware `.md`/`.pdf`/table/OCR parsing and structure-aware chunking with concise code while keeping agent caps, pause/resume, and code behavior 100% transparent; trades ~1–2 GB of Docling dependencies/weights for layout fidelity ([ADR-001](adr/001-parsing-chunking-and-kb-versioning.md)). |
| **Vector Store**                 | Single Postgres 16 + `pgvector` + FTS RRF                                                 | Avoids extra vector DB ops and makes SQL `tenant_id` isolation atomic; slightly lower peak QPS at >10M chunks than specialized engines (irrelevant at 40-tenant SaaS scale).                                                                                                                                        |
| **Reranker**                     | Local cross-encoder default behind `RerankerProtocol`                                     | Zero extra API cost/rate-limit pressure during evals; adds ~250 MB RAM footprint, with `gateway/` LLM reranker pluggable later.                                                                                                                                                                                     |
| **Embeddings vs. Chat Fallback** | Gemini-only embeddings; Ollama local fallback for chat                                    | Guarantees zero vector-space mismatch in `pgvector`; if Gemini embedding API is down during `/chat`, vector search degrades gracefully to FTS keyword search.                                                                                                                                                       |

---

## 5. Cost Control & 100,000 Requests/Month Estimate (`P6`)

### 5.1 Implemented Cost Controls

- **Lightweight Default Models:** `gemini-3.5-flash-lite` (`CHAT_MODEL`) and `gemini-3.1-flash-lite` (`JUDGE_MODEL`) configured via `.env`.
- **Local Cross-Encoder Reranking:** Eliminates per-query rerank API token spend.
- **Batching & Caching:** `ingest/` batches embeddings; `gateway/` caches repeated query embeddings and deterministic lookups (`TTL` configurable).
- **Hard Caps:** `MAX_AGENT_STEPS=6`, `MAX_TOKENS_PER_REQUEST=12000`, `MAX_REQUEST_BUDGET_USD=0.05`, `TENANT_DAILY_BUDGET_USD=2.00`, and `DAILY_SPEND_CAP_USD=5.00` guard rolling production traffic with `PROJECT_SPEND_HARD_CAP_USD` unset (`None`) by default so live tenants are never locked out across days, while dev/eval runs can opt into a cumulative hard ceiling (e.g. `25.00` USD in `eval/runner.py`).

### 5.2 Projected Monthly Cost Model (100,000 Requests/Month — Modeling Assumption)

_Note: Actual unit rates vary by Gemini tier at billing time; figures below use standard Flash-Lite-class pricing assumptions (~$0.10 / 1M input tokens, ~$0.40 / 1M output tokens, ~$0.015 / 1M embedding tokens — clearly labeled as an estimate, not observed billing)._

- **Workload Mix Assumption (100k requests/mo):**
  - 60% standard RAG queries (`~2,200` input tokens, `~250` output tokens across plan + answer + reflection)
  - 30% multi-step tool queries (`~3,500` input tokens, `~400` output tokens)
  - 10% cached / early-guardrail / short-turn queries (`~600` input tokens, `~100` output tokens)
- **Estimated Monthly Token Volume:**
  - Input tokens: `(60k * 2,200) + (30k * 3,500) + (10k * 600) = 243M input tokens/mo` -> **~$24.30/mo**
  - Output tokens: `(60k * 250) + (30k * 400) + (10k * 100) = 28M output tokens/mo` -> **~$11.20/mo**
  - Query embeddings (`~25` tokens × `80k` uncached queries = `2M` tokens) -> **~$0.03/mo**
  - Local cross-encoder reranking & Ollama fallback -> **$0.00/mo** token cost (compute only)
- **Estimated Total LLM Spend (100k req/mo):** **~$35.53/month** (**~$0.00036/request**), plus single-node Postgres/API compute (**~$40–$90/mo** depending on instance sizing).

---

## 6. Cloud Deployment Plan (`P8` — Google Cloud Reference Topology)

Atlas transitions from its local Docker Compose stack (`app`, `mock_api`, `postgres`, optional `ollama`) to a single-region managed deployment on **Google Cloud Platform (`us-central1`)**, designed for ~40 multi-tenant B2B customers (`100,000` requests/month baseline).

### 6.1 Managed Services & Container Topology
- **Application Compute (`Cloud Run`):** Deploy `atlas-app` (`FastAPI` + `Docling` + local `sentence-transformers` cross-encoder) and the downstream support/billing service (replacing `mock_api`) as containerized services built from [Dockerfile](../../Dockerfile) and stored in **Artifact Registry**. Configure `2 vCPU / 4 GiB RAM` per `atlas-app` instance to hold the `ms-marco-MiniLM-L-6-v2` reranker in warm memory, with `min-instances=1` (eliminating model cold starts) and `max-instances=10` autoscaling on concurrency (`80` req/instance). Run `python -m ingest.cli` as an on-demand **Cloud Run Job** (`atlas-ingest-job`) using the admin DDL DSN rather than inside interactive web workers.
- **Managed Vector & Transactional Database (`Cloud SQL for PostgreSQL 16`):** Single managed `Cloud SQL` PostgreSQL 16 instance (`db-custom-2-7680`: `2 vCPU`, `7.5 GiB` RAM, `50 GB` SSD, `pgvector` extension enabled, automated daily backups + 7-day PITR) storing `kb_documents`, `kb_chunks` (HNSW + GIN `tsvector`), `chat_sessions`, `chat_messages`, `approval_requests`, `request_traces`, and `budget_daily_spend`/`budget_project_spend`. Regional HA standby can be toggled for strict uptime SLAs.
- **Fallback Inference Strategy:** Primary generation uses **Vertex AI / Gemini API** (`CHAT_MODEL` and `JUDGE_MODEL` configured via env) with Gemini-only `EMBEDDING_MODEL` (degrading gracefully to Postgres `tsvector` keyword search on embedding outages). For optional fallback chat resilience in cloud without GPU nodes, `OllamaLLMProvider` can point to an internal `Cloud Run` GPU service (L4) or a secondary OpenAI-compatible regional endpoint configured strictly via `FALLBACK_BASE_URL` and `FALLBACK_MODEL`.

### 6.2 Networking, Identity & Secrets Management
- **Private VPC Networking:** Place `Cloud SQL` on a private VPC network (`Private Service Access`, public IP disabled). Route `atlas-app` and `atlas-ingest-job` egress through a **Direct VPC Egress** subnet so all SQL traffic stays off the public internet. Front `atlas-app` with an external HTTPS Load Balancer + **Cloud Armor** WAF and edge rate-limiting (paired with in-app `TenantRateLimiter` and `POST /ingest` path/admin-key guards).
- **Workload Identity & Database Least Privilege:** Bind dedicated IAM service accounts (`atlas-app-sa`, `atlas-ingest-sa`) via Cloud Run Workload Identity (zero long-lived JSON key files). Grant `atlas-app-sa` only `roles/cloudsql.client` and `roles/secretmanager.secretAccessor`. At PostgreSQL level, run schema migrations/DDL strictly under the privileged owner role (`DATABASE_ADMIN_URL` in deploy/ingest jobs) while all runtime HTTP traffic connects as non-superuser `atlas_app` (`NOSUPERUSER NOBYPASSRLS`) under `FORCE ROW LEVEL SECURITY`.
- **Secrets Management (`Secret Manager`):** Store `GEMINI_API_KEY`, `DATABASE_URL`, `DATABASE_ADMIN_URL`, `INGEST_ADMIN_API_KEY`, and `TENANT_API_KEYS` in **Google Secret Manager** with automatic rotation support and mount them into `Cloud Run` environment variables at runtime.
- **Observability & Readiness:** Forward `structlog` JSON logs (`request_id`, `tenant_id`, `guardrail_triggered`, `fallback_used`, `cost_usd`) to **Cloud Logging**, configure **Cloud Monitoring** liveness/readiness checks on `GET /healthz` and `GET /readyz`, and alert on elevated `HTTP 5xx`, open `CircuitBreaker` transitions, or `BudgetExceededError` spikes.

### 6.3 Monthly Cloud Infrastructure + Model Cost Estimate (`100,000 req/mo`)

| Cost Component | Sizing / Assumption | Estimated Monthly Cost (USD) |
|---|---|---|
| **Cloud Run (`atlas-app` + backend API)** | `1` warm instance (`2 vCPU / 4 GiB`) + burst scaling for 100k req/mo | ~$65–$95 / mo |
| **Cloud SQL (`PostgreSQL 16` + `pgvector`)** | `db-custom-2-7680` + `50 GB` SSD (`~$90` Zonal / `~$170` Regional HA) | ~$90–$170 / mo |
| **Networking, Secret Manager & Registry** | Direct VPC egress, Artifact Registry, Secrets, Cloud Armor, Logs | ~$15–$25 / mo |
| **Gemini Model & Embedding Spend** | Section 5.2 workload mix (`243M` in / `28M` out / `2M` emb tokens) | ~$35.53 / mo |
| **Total Estimated Production Run-Rate** | Zonal dev-prod -> Regional HA production | **~$205–$325 / month** |
