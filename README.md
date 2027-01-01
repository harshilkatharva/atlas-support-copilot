# Atlas Support Copilot

**Atlas** is a multi-tenant AI support copilot for Northwind Cloud (`acme`, `globex`, `initech`, `soylent`). It answers customer questions from tenant-isolated knowledge bases with citations, performs safe read/write actions via an MCP tool server with human-in-the-loop approval for state-changing actions, enforces input/output guardrails, and logs per-request cost and latency traces.

> **Project Status:** Complete 3-layer multi-tenant support copilot (`core/`, `ingest/`, `retrieval/`, `memory/`, `prompts/`, `rag/`, `agent/`, `mcp_server/`, `guardrails/`, `gateway/`, `app/`, `eval/`), container stack, CI pipeline, live evaluation report, and `P8` Cloud Deployment Plan verified in [GOAL.md](GOAL.md) and [docs/design.md](docs/design.md).

---

## Architecture Summary (3 Layers)
1. **Layer 1 — API, Small Web UI & Guardrails Edge (`app/`, `guardrails/`):** FastAPI (`GET /` Small Web UI, `POST /chat` JSON & SSE supporting `mode="rag"` and `mode="agent"`, `POST /ingest`, `GET /approvals`, `POST /approvals/{id}/decision`, `GET /traces`, `GET /budgets`, `GET /sessions/{id}`, `GET /healthz`, `GET /readyz`), Pydantic v2 schemas, `TenantContext`, per-tenant `TenantRateLimiter` (`429` + `Retry-After`), bounded session memory (`20` messages or `5,000` tokens with `50%` unpinned compaction & selective pinning), and `InputGuardrail` / `OutputGuardrail`.
2. **Layer 2 — Agent Runtime & Approvals (`agent/`, `agent/approvals/`):** Plain Python `asyncio` state machine with inspectable `ExecutionPlan`, parallel read batches, ticket-to-order auto-hydration, hard caps (`MAX_AGENT_STEPS`, `MAX_TOKENS_PER_REQUEST`, `MAX_WALL_CLOCK_SECONDS`), human approval pause/resume (`PostgresApprovalStore` RLS + atomic `idempotency_key=approval_id` + pinned session decision), and bounded `EvidenceReflector`.
3. **Layer 3 — Backends & Evaluation (`ingest/`, `retrieval/`, `mcp_server/`, `gateway/`, `eval/`):**
   - `ingest/` & `retrieval/`: Docling layout/table/OCR PDF + Markdown parser, `HybridChunker` (`tiktoken`), PostgreSQL 16 + `pgvector` + `tsvector` RRF hybrid search (SQL `WHERE tenant_id = %s` + RLS), local `CrossEncoderReranker`, and indirect prompt-injection sanitization.
   - `mcp_server/`: Official `mcp` Python SDK exposing `get_ticket`, `get_order_status`, and `draft_refund` over `mock_api` with `RetryPolicy` exponential backoff and `504` timeout handling.
   - `gateway/`: Single choke point for model calls (`GoogleLLMProvider`, `GoogleEmbeddingProvider`, `OllamaLLMProvider` circuit-breaker chat fallback, `PricingCalculator`, `BudgetTracker`, `PostgresTraceStore` / `InMemoryTraceStore`, structured JSON observability with secret redaction).
   - `eval/`: `46`-case evaluation suite (`questions.csv`, including `pii_and_refusal`), 5 deterministic code graders, calibrated `LLMJudge`, 3-trial V1 vs V2 comparison, and 95% Wilson / paired bootstrap CIs (`eval/REPORT.md`).

---

## Key Documentation
- [GOAL.md](GOAL.md) — Live milestone & requirement checklist (`C1`–`C7`, `A1`–`A7`, `P1`–`P8`)
- [docs/design.md](docs/design.md) — Detailed 3-layer design, subsystem contracts, trade-offs, 100k req/mo cost model, and GCP Cloud Deployment Plan (`P8`, Section 6)
- [docs/flows.md](docs/flows.md) — Separate flows, diagram slots (reality-verified post-implementation), and short descriptions
- [docs/BUSINESS_RULES.md](docs/BUSINESS_RULES.md) — Domain invariants, policy precedence, tenant isolation, and approval rules
- [docs/adr/](docs/adr/) — Architectural Decision Records (`001`–`008`)
- [SECURITY.md](SECURITY.md) — Threat model, security controls, and explicit gaps
- [eval/REPORT.md](eval/REPORT.md) — Live two-version evaluation report (`46` cases x `3` trials, V1 `87.7%` vs V2 `97.1%`, calibration `kappa=1.000`, `$0.312058 USD`)
- [AI_USAGE.md](AI_USAGE.md) — AI assistant usage & verification log

---

## Quickstart

```bash
cp .env.example .env
# Add GEMINI_API_KEY in .env (never commit .env)

# If upgrading an existing Postgres volume from before least-privilege `atlas_app` init:
# docker compose down -v
docker compose up --build -d
docker compose exec app python -m ingest.cli --path kb --tenant all
make lint && make typecheck && make test

# Run offline CI-safe evaluation (dry-run across 46 cases x 3 trials)
.venv/bin/python -m eval.run_eval --dry-run --trials 3

# Or run live evaluation against running Postgres + pgvector + mock_api + Gemini
make eval
```

To enable the optional local Ollama fallback container in Compose:
```bash
docker compose --profile fallback up --build -d
```

### Verification Walkthrough Scenarios
1. **Grounded Policy Query (`acme`):** Ask about Acme's current monthly uptime SLA (`99.9%` / `4h` P1) or active `v2.0` refund terms (`14` days / `<= 100h`) via `GET /` Web UI or `POST /chat`, returning clean prose + grounded `v2.0` citations (or `[]` with explicit abstention on unsupported questions).
2. **Approval Pause & Resume (`ORD-1042`):** Request a refund review for `ORD-1042` under `mode="agent"` (Compose sets `REFERENCE_UTC_DATE=2026-12-09` matching starter `orders.json`); verify `awaiting_approval` pause -> approve/reject via `POST /approvals/{id}/decision` (or Web UI) -> confirm `pinned=True` outcome in `GET /sessions/{session_id}`.
3. **Prompt Injection & Tenant Isolation Defense:** Query `acme` archive injection fixture (`Q11`) or cross-tenant probe (`ORD-2001` as `acme`); inspect `/traces` (`GET /traces`, `GET /budgets`) confirming blocked actions and zero foreign data.
4. **Fault Handling & Resilience:** Trigger `mock_api /_faults` (`X-Inject-Status: 503` / `X-Inject-Delay-Ms`) or test SSE streaming (`python -m app.sse_client --tenant acme --query "What is Acme's refund window?"`) verifying retry/fallback behavior and correlated `request_id` traces.

### Live Integration Tests
Unit tests run offline with mocked external providers by default. Live integration tests (calling real PostgreSQL + `pgvector` and Gemini APIs) are gated behind `INTEGRATION_TEST=1`:

```bash
docker compose up -d postgres --wait
INTEGRATION_TEST=1 DATABASE_URL=postgresql+psycopg://atlas:atlas@127.0.0.1:5432/atlas .venv/bin/pytest tests/integration/ -v
```

---

## Demo Video

- **Watch Demo Recording (Google Drive):** [Atlas Support Copilot — 5-Minute Walkthrough](https://drive.google.com/drive/folders/1TlxVOKOteaLCU6X3DfM4V7B11MxY0kpQ?usp=sharing)
- **What the Video Covers:**
  - **System Startup & 3-Layer Architecture:** Docker Compose stack (`postgres` + `pgvector`, `mock_api`, `app`), KB ingestion across all 4 tenants, and module boundaries across `app/`, `guardrails/`, `agent/`, `mcp_server/`, `retrieval/`, and `gateway/`.
  - **Grounded Policy RAG & SSE Citations:** Streaming responses over Server-Sent Events in the Web UI (`GET /`), active `v2.0` vs. superseded `v1.0` policy precedence, expandable source citations, and persistent session history.
  - **Tool Execution & Human-in-the-Loop Approval Flow:** Multi-step MCP tool calls (`get_ticket`, `get_order_status`) pausing prior to `draft_refund`, demonstrating both human rejection (`Reject` skipping refund execution) and approval (`Approve` creating a verified `draft_id` with `idempotency_key=approval_id`).
  - **Security, Guardrails & Tenant Isolation:** Direct jailbreak/prompt-extraction blocking (`InputGuardrail`), indirect prompt-injection resilience on retrieved KB fixtures, and strict cross-tenant isolation across SQL/RLS and MCP tools.
  - **Fault Handling & Tenant-Scoped Observability:** Graceful `mock_api` fault-injection (`503`) retries and fallback handling, correlated `GET /traces` request telemetry, and tenant-scoped `GET /budgets` daily spend status.

---

## Known Limits & Scope Notes
- **Document Parsing Scope & Enterprise Format Roadmap:** `ingest/parser.py` integrates **`Docling`** (`DocumentConverter`) for layout-aware `.pdf` table, column, and OCR parsing alongside `.md` frontmatter parsing and heading-aware `tiktoken` chunking (`ingest/chunker.py`). Currently, `discover_kb_files()` scopes ingestion to `.md` and `.pdf` (`SUPPORTED_EXTENSIONS = {".md", ".pdf"}`); future production expansion will broaden `ingest/` to arbitrary enterprise upload formats (`.docx`, `.pptx`, `.html`, images) alongside pre-ingest malware scanning ([ADR-001](docs/adr/001-parsing-chunking-and-kb-versioning.md), [SECURITY.md](SECURITY.md)).
- Embeddings rely exclusively on the configured Gemini embedding model (no local embedding fallback, avoiding mixed vector spaces; retrieval degrades to FTS keyword search if embedding calls fail).
- `docker-compose.yml` anchors `REFERENCE_UTC_DATE=2026-12-09` by default so seeded `orders.json` / `tickets.json` eligibility checks remain reproducible; unset `REFERENCE_UTC_DATE` in `.env` for live wall-clock UTC evaluation in production.
- Cloud deployment (`P8`) is specified as a 1-page GCP architecture and cost plan in Section 6 of [docs/design.md](docs/design.md) without a live provisioned cloud environment in this local Compose repository.
