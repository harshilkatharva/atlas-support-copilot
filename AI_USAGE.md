# AI Usage Log (`AI_USAGE.md`)

This file records where AI coding assistants were used while building **Atlas Support Copilot** and what was verified manually.

> **Policy:** Only verified checks, tested behaviors, and observed outputs are recorded as completed.

---

## 1. Architecture, ADRs & Documentation
- **Where Used:** Used an AI coding assistant to help draft initial templates and structure for `docs/design.md`, `docs/flows.md`, `docs/adr/001`–`008`, `docs/BUSINESS_RULES.md`, `SECURITY.md`, `eval/REPORT.md`, `GOAL.md`, and `README.md`.
- **Manual Decisions & Overrides Applied:**
  - Selected **`Docling`** (`DocumentConverter`) + YAML/`pymupdf` metadata extraction and heading-aware `tiktoken` (`cl100k_base`) chunking in `ingest/` (amended in [ADR-001](docs/adr/001-parsing-chunking-and-kb-versioning.md) to replace an initial LlamaIndex parser/splitter baseline).
  - Set default Gemini chat model to `gemini-flash-lite-3.5` and eval judge model to `gemini-flash-lite-3.1` (via `.env`), removed local embedding fallback (Gemini embeddings only), and kept lightweight local Ollama fallback for chat generation.
  - Added Tier 1 Small Web UI bonus feature, session memory bounds (`20` messages or `5,000` tokens with `~2,500`-token first-half `gateway/` summarization), and HITL return of decision + reviewer description to the session.
  - Set default reranker to lightweight local cross-encoder behind a swappable `gateway/` interface.
  - Required paused `draft_refund` responses to return both a helpful user-facing answer and explicit human-review status notice.
  - Deferred Cloud Plan (`P8`) provider selection until Tier 1–3 completion.
- **Manual Verification:** Reviewed all ADRs, business rules, and component contracts before starting implementation.

## 2. Starter Bundle & Implementation (`mock_api/`, `ingest/`, `retrieval/`, `agent/`, `mcp_server/`, `gateway/`, `guardrails/`, `eval/`)
- **Starter Bundle & `mock_api/`:** Used an AI coding assistant to help generate synthetic KB documents (`kb/` across `acme`, `globex`, `initech`, `soylent`: 40 `.md` + 20 `.pdf` including superseded policy versions, messy PDF formatting, and embedded prompt-injection traps), `tickets.json`, `orders.json`, `questions.csv` (36 sample questions), the FastAPI `mock_api/` service (with tenant checks, idempotent refund drafts, and `/_faults` / header fault injection), `pyproject.toml`, `.env.example`, `Makefile`, `docker-compose.yml`, and `.github/workflows/ci.yml`.
- **Manual / Local Verification (M2):** Ran `.venv/bin/ruff check .` (0 errors), `.venv/bin/ruff format --check .` (30 files formatted), `.venv/bin/mypy .` (0 errors in 14 source files), and `.venv/bin/pytest -v` (`31 passed` across `tests/test_mock_api.py` and `tests/test_starter_bundle.py`).
- **Tier 1A (`core/`, `gateway/` embeddings/resilience/observability, `ingest/`, `retrieval/`):** Used an AI coding assistant to implement centralized `core.config.Settings`, the modular `gateway/embedding/` subpackage (`EmbeddingProvider` protocol, `GoogleEmbeddingProvider`, and `EmbeddingProviderManager` / `EmbeddingService` alias with batched Gemini-only calls, LRU query cache, and jittered retry policy), `structlog` JSON observability with API-key redaction, the **`Docling`** (`DocumentConverter`) + YAML/`pymupdf` metadata parser and heading-aware `tiktoken` (`cl100k_base`) chunker ingestion pipeline (`ingest/parser.py`, `ingest/chunker.py`), and `PGVectorStoreAdapter` + `RetrievalService` (SQL `WHERE tenant_id = %s` + RLS, `pgvector` + `tsvector` RRF with active-version precedence, `CrossEncoderReranker`, and prompt-injection sanitization).
- **Manual / Local Verification (M3):** Post-`Docling` amendment full-suite verification passed `.venv/bin/ruff check .` (0 errors), `.venv/bin/ruff format --check .` (78 files formatted), `.venv/bin/mypy .` (0 errors in 62 source files), and `.venv/bin/pytest -q` (`73 passed, 3 skipped` — the 3 live-platform integration tests `tests/integration/gateway/test_google_embedding_integration.py` and `tests/integration/retrieval/test_pgvector_retrieval_integration.py` are gated by `INTEGRATION_TEST=1`).
- **Testing & Documentation Governance Updates:**
  - **Live-Platform Integration Test Rule:** Live external-service integration tests (such as `test_google_embedding_integration.py` for Gemini embeddings and `test_pgvector_retrieval_integration.py` for Postgres + `pgvector`) are placed under `tests/integration/` and gated by `INTEGRATION_TEST=1` (`tests/conftest.py`) so default offline `pytest` runs remain deterministic and avoid unintended API spend.
  - **Docling Parsing Amendment & Format Scope:** Updated [ADR-001](docs/adr/001-parsing-chunking-and-kb-versioning.md), [docs/design.md](docs/design.md), [docs/flows.md](docs/flows.md), [README.md](README.md), [SECURITY.md](SECURITY.md), and [GOAL.md](GOAL.md) to reflect that `Docling` (`DocumentConverter`) + `tiktoken` chunking is now integrated in `ingest/` for `.md` and `.pdf` files, while `discover_kb_files()` remains scoped to `.md` and `.pdf` (future production expansion: arbitrary enterprise formats such as `.docx`, `.pptx`, `.html`, and pre-ingest malware scanning).
- *Entries for `app/`, `agent/`, `mcp_server/`, `guardrails/`, and `eval/` will be added as each milestone is implemented and verified.*

## 3. Observed Total Model Spend
- **Recorded Spend:** `$0.00 USD` (no live API calls executed yet; budget cap `< $25.00 USD`).
