# AI Usage Log (`AI_USAGE.md`)

This file records where AI coding assistants were used while building **Atlas Support Copilot** and what was verified manually.

> **Policy:** Only verified checks, tested behaviors, and observed outputs are recorded as completed.

---

## 1. Architecture, ADRs & Documentation
- **Where Used:** Used an AI coding assistant to help draft initial templates and structure for `docs/design.md`, `docs/flows.md`, `docs/adr/001`–`008`, `docs/BUSINESS_RULES.md`, `SECURITY.md`, `eval/REPORT.md`, `GOAL.md`, and `README.md`.
- **Manual Decisions & Overrides Applied:**
  - Selected **LlamaIndex** for document parsing & auto-metadata extraction in `ingest/`.
  - Set default Gemini chat model to `gemini-flash-lite-3.5` and eval judge model to `gemini-flash-lite-3.1` (via `.env`), removed local embedding fallback (Gemini embeddings only), and kept lightweight local Ollama fallback for chat generation.
  - Added Tier 1 Small Web UI bonus feature, session memory bounds (`20` messages or `5,000` tokens with `~2,500`-token first-half `gateway/` summarization), and HITL return of decision + reviewer description to the session.
  - Set default reranker to lightweight local cross-encoder behind a swappable `gateway/` interface.
  - Required paused `draft_refund` responses to return both a helpful user-facing answer and explicit human-review status notice.
  - Deferred Cloud Plan (`P8`) provider selection until Tier 1–3 completion.
- **Manual Verification:** Reviewed all ADRs, business rules, and component contracts before starting implementation.

## 2. Starter Bundle & Implementation (`mock_api/`, `ingest/`, `retrieval/`, `agent/`, `mcp_server/`, `gateway/`, `guardrails/`, `eval/`)
- **Starter Bundle & `mock_api/`:** Used an AI coding assistant to help generate synthetic KB documents (`kb/` across `acme`, `globex`, `initech`, `soylent`: 40 `.md` + 20 `.pdf` including superseded policy versions, messy PDF formatting, and embedded prompt-injection traps), `tickets.json`, `orders.json`, `questions.csv` (36 sample questions), the FastAPI `mock_api/` service (with tenant checks, idempotent refund drafts, and `/_faults` / header fault injection), `pyproject.toml`, `.env.example`, `Makefile`, `docker-compose.yml`, and `.github/workflows/ci.yml`.
- **Manual / Local Verification (M2):** Ran `.venv/bin/ruff check .` (0 errors), `.venv/bin/ruff format --check .` (30 files formatted), `.venv/bin/mypy .` (0 errors in 14 source files), and `.venv/bin/pytest -v` (`31 passed` across `tests/test_mock_api.py` and `tests/test_starter_bundle.py`).
- *Entries for `ingest/`, `retrieval/`, `app/`, `agent/`, `mcp_server/`, `gateway/`, `guardrails/`, and `eval/` will be added as each milestone is implemented and verified.*

## 3. Observed Total Model Spend
- **Recorded Spend:** `$0.00 USD` (no live API calls executed yet; budget cap `< $25.00 USD`).
