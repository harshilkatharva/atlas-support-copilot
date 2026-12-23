# Atlas Support Copilot

**Atlas** is a multi-tenant AI support copilot for Northwind Cloud (`acme`, `globex`, `initech`, `soylent`). It answers customer questions from tenant-isolated knowledge bases with citations, performs safe read/write actions via an MCP tool server with human-in-the-loop approval for state-changing actions, enforces input/output guardrails, and logs per-request cost and latency traces.

> **Project Status:** Complete 3-layer multi-tenant support copilot (`core/`, `ingest/`, `retrieval/`, `memory/`, `prompts/`, `rag/`, `agent/`, `mcp_server/`, `guardrails/`, `gateway/`, `app/`, `eval/`), container stack, CI pipeline, and live evaluation report verified in [GOAL.md](GOAL.md); Cloud Deployment Plan (`P8`) pending finalization in [docs/design.md](docs/design.md).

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
- [docs/design.md](docs/design.md) — Detailed 3-layer design, subsystem contracts, trade-offs, 100k req/mo cost model, and Cloud Plan (`P8` placeholder pending finalization in Section 6)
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

### Live Integration Tests
Unit tests run offline with mocked external providers by default. Live integration tests (calling real PostgreSQL + `pgvector` and Gemini APIs) are gated behind `INTEGRATION_TEST=1`:

```bash
docker compose up -d postgres --wait
INTEGRATION_TEST=1 DATABASE_URL=postgresql+psycopg://atlas:atlas@127.0.0.1:5432/atlas .venv/bin/pytest tests/integration/ -v
```

---

## Known Limits & Scope Notes
- **Document Parsing Scope & Enterprise Format Roadmap:** `ingest/parser.py` integrates **`Docling`** (`DocumentConverter`) for layout-aware `.pdf` table, column, and OCR parsing alongside `.md` frontmatter parsing and heading-aware `tiktoken` chunking (`ingest/chunker.py`). Currently, `discover_kb_files()` scopes ingestion to `.md` and `.pdf` (`SUPPORTED_EXTENSIONS = {".md", ".pdf"}`); future production expansion will broaden `ingest/` to arbitrary enterprise upload formats (`.docx`, `.pptx`, `.html`, images) alongside pre-ingest malware scanning ([ADR-001](docs/adr/001-parsing-chunking-and-kb-versioning.md), [SECURITY.md](SECURITY.md)).
- Embeddings rely exclusively on the configured Gemini embedding model (no local embedding fallback, avoiding mixed vector spaces; retrieval degrades to FTS keyword search if embedding calls fail).
- Cloud deployment topology and monthly run-rate estimates (`P8`) are currently a deferred placeholder in Section 6 of [docs/design.md](docs/design.md) pending finalization.
