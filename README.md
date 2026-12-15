# Atlas Support Copilot

**Atlas** is a multi-tenant AI support copilot for Northwind Cloud (`acme`, `globex`, `initech`, `soylent`). It answers customer questions from tenant-isolated knowledge bases with citations, performs safe read/write actions via an MCP tool server with human-in-the-loop approval for state-changing actions, enforces input/output guardrails, and logs per-request cost and latency traces.

> **Project Status:** Architecture, ADRs, business rules, and design documentation are drafted (`M1` baseline). Implementation of starter data, Tier 1 Core RAG, Tier 2 Agentic Behaviour, and Tier 3 Production Readiness is tracked in [GOAL.md](GOAL.md).

---

## Architecture Summary (3 Layers)
1. **Layer 1 — API, Small Web UI & Guardrails Edge (`app/`, `guardrails/`):** FastAPI (`GET /` Small Web UI [Tier 1 Bonus], `POST /chat` JSON & SSE, `POST /ingest`, `POST /approvals/{id}/decision`, `GET /healthz`, `GET /readyz`), Pydantic v2 schemas, `TenantContext`, per-tenant rate limiting, session memory (`20` messages or `5,000` tokens, truncating first half `~2,500` tokens into a `gateway/` summary), and input/output guardrails.
2. **Layer 2 — Agent Runtime (`agent/`):** Plain Python `asyncio` state machine with inspectable planning, hard caps on steps/tokens/wall-clock time, human approval pause/resume (`draft_refund` returns a grounded user-facing answer + human-review notice; approve/reject returns the decision + description back to the session), and bounded evidence reflection.
3. **Layer 3 — Backends (`ingest/`, `retrieval/`, `mcp_server/`, `gateway/`):**
   - `ingest/` & `retrieval/`: Docling PDF parsing + YAML/`pymupdf` metadata & `tiktoken` chunking -> PostgreSQL 16 + `pgvector` + `tsvector` RRF hybrid search + local cross-encoder reranker (`RerankerProtocol`, swappable to `gateway/`).
   - `mcp_server/`: Official `mcp` Python SDK exposing `get_ticket`, `get_order_status`, and `draft_refund` over `mock_api`.
   - `gateway/`: Single choke point for all model calls (`google-genai` defaults `CHAT_MODEL=gemini-3.5-flash-lite`, `JUDGE_MODEL=gemini-3.1-flash-lite`, and `EMBEDDING_MODEL=gemini-embedding-001` configured in `.env`, plus lightweight local `Ollama` chat fallback; no embedding fallback).

---

## Key Documentation
- [GOAL.md](GOAL.md) — Live milestone & requirement checklist (`C1`–`C7`, `A1`–`A7`, `P1`–`P8`)
- [docs/design.md](docs/design.md) — Detailed 3-layer design, subsystem contracts, trade-offs, 100k req/mo cost model, and Cloud Plan (`P8`, TBD post-implementation)
- [docs/flows.md](docs/flows.md) — Separate flows, diagram slots (reality-verified post-implementation), and short descriptions
- [docs/BUSINESS_RULES.md](docs/BUSINESS_RULES.md) — Domain invariants, policy precedence, tenant isolation, and approval rules
- [docs/adr/](docs/adr/) — Architectural Decision Records (`001`–`008`)
- [SECURITY.md](SECURITY.md) — Threat model, security controls, and explicit gaps
- [eval/REPORT.md](eval/REPORT.md) — Evaluation harness specification & results template
- [AI_USAGE.md](AI_USAGE.md) — AI assistant usage & verification log

---

## Planned Quickstart (Once Stack & `Makefile` Are Implemented)

```bash
cp .env.example .env
# Add GEMINI_API_KEY in .env (never commit .env)

docker compose up --build -d
make ingest
make test
make eval
```

### Live Integration Tests
Unit tests run offline with mocked external providers by default. Live integration tests (calling real PostgreSQL + `pgvector` and Gemini APIs) are gated behind `INTEGRATION_TEST=1`:

```bash
INTEGRATION_TEST=1 pytest tests/integration/ -v
```

---

## Known Limits & Scope Notes
- **Document Parsing Scope & Enterprise Format Roadmap:** `ingest/parser.py` already integrates **`Docling`** (`DocumentConverter`) for layout-aware `.pdf` table, column, and OCR parsing alongside YAML/`pymupdf` metadata extraction and heading-aware `tiktoken` chunking (`ingest/chunker.py`). Currently, `discover_kb_files()` scopes ingestion to `.md` and `.pdf` (`SUPPORTED_EXTENSIONS = {".md", ".pdf"}`); future production expansion will broaden `ingest/` to arbitrary enterprise upload formats (`.docx`, `.pptx`, `.html`, images, etc.) alongside pre-ingest malware scanning ([ADR-001](docs/adr/001-parsing-chunking-and-kb-versioning.md), [SECURITY.md](SECURITY.md)).
- Embeddings rely exclusively on the configured Gemini embedding model (no local embedding fallback, avoiding mixed vector spaces; retrieval degrades to FTS keyword search if embedding calls fail).
- Cloud deployment target (`P8`) will be finalized in `docs/design.md` after Tier 1–3 implementation and evaluation are complete.
- Verified model spend (`< $25.00 USD`) and end-to-end execution results will be recorded after final evaluation.
