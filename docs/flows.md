# Atlas Support Copilot — System & Subsystem Flows

> **Flow Governance Rule:** Per project governance, Mermaid execution diagrams are recorded **only after** the corresponding subsystem is implemented, executed, and observed at runtime. Each section below provides a concise flow description now and holds the verified Mermaid diagram slot for its milestone.

---

## 1. Overall Application Flow (3 Layers + Small Web UI)
- **Short Description:** Users interact through the Tier 1 Small Web UI (`GET /`) or API clients (`POST /chat` JSON/SSE). FastAPI (`app/`) resolves `TenantContext`, enforces per-tenant rate limits, loads bounded session memory (`20` msgs / `5,000` tokens), and runs input guardrails (`guardrails/`). The plain Python agent state machine (`agent/`) plans and executes retrieval (`retrieval/`), read/write MCP tools (`mcp_server/` -> `mock_api/`), HITL approval checkpoints, and evidence reflection—routing all model calls exclusively through `gateway/` (`gemini-flash-lite-3.5` default, `Ollama` chat fallback).
- **Verified Flow Diagram:** *Pending `M4`–`M7` end-to-end execution verification.*

---

## 2. Ingestion Pipeline (`ingest/`) — `C2`
- **Short Description:** Reads `.md` and messy `.pdf` files from `kb/<tenant>/` via LlamaIndex (`MarkdownNodeParser`, `PyMuPDFReader`), auto-extracts metadata (`tenant`, `doc_id`, `version`, `effective_date`, `status`), normalizes text, chunks with heading breadcrumbs (`SentenceSplitter`), batches Gemini embeddings through `gateway/`, and upserts chunks + `tsvector` into PostgreSQL + `pgvector`.
- **Verified Flow Diagram:** *Pending `M3` implementation and execution verification.*

---

## 3. Retrieval & Sanitization (`retrieval/`) — `C3`, `C4`, `P3`
- **Short Description:** Embeds the query via `gateway/` (Gemini `EMBEDDING_MODEL`, falling back to FTS-only if embeddings fail), runs mandatory `WHERE tenant_id = :tenant_id` vector cosine + Postgres `tsvector` queries, fuses candidates with RRF + active-version boost, reranks via local cross-encoder (`RerankerProtocol`), and sanitizes/wraps untrusted chunks against indirect prompt injection.
- **Verified Flow Diagram:** *Pending `M3` implementation and execution verification.*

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
