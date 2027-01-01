# Atlas Support Copilot — Project Goal & Milestone Tracker

> **Governance Rule:** Follow Tier order (`Tier 1 -> Tier 2 -> Tier 3`), integrating **only selected Bonus features** into the tier/milestone they affect. Progress is tracked by flexible step-by-step **Milestones (`M1`–`M8`)** at our own pace (1 or multiple milestones per session). Tests are written blindly from specs and real-world scenarios (`tests/`), and implementation code is fixed to pass them. Every code change must pass `ruff check .`, `ruff format --check .`, `mypy .`, and `pytest`. Flow diagrams in `docs/flows.md` are recorded only after real code execution.

- **Current Phase:** `M1`–`M8` Verified (All Tiers `C1`–`C7`, `A1`–`A7`, `P1`–`P8` Complete)
- **Active Milestone:** `M8` Verified (`P8` Cloud Plan Finalized in `docs/design.md` Section 6)
- **Dev / Eval Build Spend:** `$0.312058 / $25.00 USD` (Live `eval/REPORT.md` evaluation run, plus minor live integration smoke checks; runtime `PROJECT_SPEND_HARD_CAP_USD` defaults to `None` / unlimited in production, while rolling daily caps remain active)
- **Tenants (Starter Bundle):** `acme`, `globex`, `initech`, `soylent`

---

## Step-by-Step Milestones (`M1`–`M8`)

| Milestone | Scope | Component Area | Status | Done When |
|---|---|---|---|---|
| `M1` | Architecture, ADRs, Business Rules, Security Model & Governance Setup | `docs/`, `SECURITY.md`, `GOAL.md` | `[x]` | `docs/adr/001`–`008`, `docs/BUSINESS_RULES.md`, `docs/design.md`, `docs/flows.md`, `SECURITY.md`, and `GOAL.md` reviewed and confirmed |
| `M2` | Synthetic Starter Bundle & Repo Skeleton (`kb/`, `mock_api/`, `tickets.json`, `orders.json`, `questions.csv`, `pyproject.toml`, `Makefile`, `docker-compose.yml`) | `kb/`, `mock_api/`, `tests/` | `[x]` | 60 docs (40 `.md`, 20 `.pdf`) across 4 tenants with traps, `mock_api` with fault injection, `questions.csv` (36 rows), `ruff check .`, `ruff format --check .`, `mypy .`, and `pytest -v` (31 passed) verified |
| `M3` | Tier 1A — Postgres+pgvector Schema, Ingestion & Hybrid Retrieval (`C2`, `C3`, `C4`) | `core/`, `gateway/`, `ingest/`, `retrieval/`, `tests/` | `[x]` | `ruff check .` (0 errors, 77 files formatted), `mypy .` (61 files clean), `pytest -v` (`64 passed, 1 skipped` live-Postgres integration test gated by `INTEGRATION_TEST=1`); real M3 ingest & retrieval flows verified in `docs/flows.md` |
| `M4` | Tier 1B — FastAPI Service, Grounded Citations, Session Memory, SSE & Small Web UI (Tier 1 Bonus) (`C1`, `C5`, `C6`, `C7`) | `app/`, `memory/`, `rag/`, `prompts/`, `app/static/`, `gateway/llm/`, `gateway/pricing.py`, `tests/` | `[x]` | `.venv/bin/ruff check .` (0 errors), `.venv/bin/ruff format --check .` (116 files formatted), `.venv/bin/mypy .` (0 issues in 100 source files), `.venv/bin/pytest -q` (`111 passed, 7 skipped`), plus `INTEGRATION_TEST=1 .venv/bin/pytest tests/integration/gateway/test_google_llm_integration.py -v` (`3 passed`); modular `app/main.py` + `app/dependencies.py` + `app/routes/`, `memory/`, `rag/` + `prompts/`, `PricingCalculator`, & 50% unpinned compaction flows verified in `docs/flows.md` |
| `M5` | Tier 2A — MCP Server, Bounded Agent Loop (`planner`/`guards`/`executor`/`refiner`/`synthesizer`/`runtime` with parallel read batches, auto-hydration, refinement & partial step-cap synthesis), Planning & Arg Validation (`A1`, `A2`, `A3`, `A7`) | `mcp_server/`, `agent/`, `prompts/`, `tests/` | `[x]` | `.venv/bin/ruff check .` (0 errors, 138 files formatted), `.venv/bin/mypy .` (0 issues in 122 source files), `.venv/bin/pytest tests/unit/agent/ -v` (`30 passed`), full unit run `.venv/bin/pytest -q --durations=10` (`189 passed, 8 skipped` in `92.95s`); connected live workflow integration test added at `tests/integration/agent/test_agent_workflow_integration.py` |
| `M6` | Tier 2B — Human Approval Pause/Resume, Reflection & Tool Resilience (`A4`, `A5`, `A6`) | `agent/`, `agent/approvals/`, `app/`, `gateway/`, `mcp_server/`, `prompts/`, `tests/` | `[x]` | `agent/approvals/` (`ApprovalService`, `PostgresApprovalStore` atomic `WHERE status IN ('pending', 'execution_failed') RETURNING *` + `FORCE RLS`, `InMemoryApprovalStore`), `EvidenceReflector` (`agent/reflector.py`, `MAX_REFLECTION_REVISIONS=2`), `RetryPolicy` + `ToolTimeoutError` (`A6`), `mode="agent"` + `/approvals/{id}/decision` API & Web UI verified (`ruff` clean, `mypy .` 134 files clean, full `pytest` green); Tier 2 flows verified in `docs/flows.md` |
| `M7` | Tier 3A — LLM Gateway (incl. Selected Bonuses: Second Provider Adapter & Per-Tenant Budgets), Guardrails, Prompt Injection & Observability (`P2`, `P3`, `P4`, `P5`, `P6`) | `gateway/`, `guardrails/`, `app/`, `tests/` | `[x]` | Implemented `guardrails/` (`InputGuardrail`, `OutputGuardrail`, `GuardrailService`), `OllamaLLMProvider` (`gateway/llm/ollama_provider.py`), `CircuitBreaker` (`gateway/circuit_breaker.py`), `BudgetTracker` (`gateway/budgets.py`), `TenantRateLimiter` (`app/rate_limit.py`), and `PostgresTraceStore`/`InMemoryTraceStore` (`gateway/traces.py` + `GET /traces` & `GET /budgets`); verified via `ruff`, `mypy`, and unit/API tests (`docs/flows.md` Section 7 & `SECURITY.md` updated) |
| `M8` | Tier 3B — Evaluation Harness, Docker Clean-Clone, CI, Cloud Plan & Final Verification (`P1`, `P7`, `P8`) | `eval/`, `Dockerfile`, `docker-compose.yml`, `.github/`, `docs/` | `[x]` | `eval/` live run (`46` cases x `3` trials, `22`-sample calibration `kappa=1.000`, V1 `87.7%` -> V2 `97.1%`, delta `+0.094`, `$0.312058 USD` in `eval/REPORT.md`), `.github/workflows/ci.yml` (`ruff`, `mypy`, `pytest`, offline `eval` `--dry-run` smoke), `Dockerfile` + `docker-compose.yml` (`atlas_app` RLS + `ollama` fallback profile + `REFERENCE_UTC_DATE`), `docs/flows.md` Section 8, and `P8` Cloud Plan (`docs/design.md` Section 6) verified |

---

## Tier 1: Core RAG Service (`C1`–`C7`)

| ID | Requirement | Component | Status | Verification Evidence |
|---|---|---|---|---|
| `C1` | FastAPI service (`POST /chat`, `POST /ingest`, `GET /healthz`, `GET /readyz`) with Pydantic v2 schemas | `app/`, `rag/` | `[x]` | Verified (`app/main.py`, `app/dependencies.py`, `app/routes/{system,ingest,chat,sessions}.py`, `app/schemas.py`, `app/auth.py`, `rag/service.py`; `ruff` clean, `mypy .` 100 files clean, `pytest -q`: `111 passed, 7 skipped`) and [docs/flows.md](docs/flows.md#1-overall-application-flow-complete-end-to-end-architecture-verified-through-m8) |
| `C2` | Ingest KB (`kb/` MD + messy PDFs) using Docling + YAML/pymupdf parsing + auto-metadata (`tenant`, `source`, `section`, `version`, `status`), chunk, Gemini embed, store in Postgres+pgvector | `ingest/`, `gateway/` | `[x]` | Verified via `tests/unit/ingest/test_parser_and_chunker.py`, `tests/unit/gateway/test_embedding_service.py`, [ADR-001](docs/adr/001-parsing-chunking-and-kb-versioning.md), and [docs/flows.md](docs/flows.md#2-ingestion-pipeline-ingest--c2) |
| `C3` | Hybrid search (pgvector cosine + Postgres `tsvector` FTS via RRF) + local cross-encoder reranker (`RerankerProtocol`) | `retrieval/` | `[x]` | Verified via `tests/unit/retrieval/test_fusion_reranker_sanitizer.py`, `tests/unit/retrieval/test_tenant_isolation_and_service.py`, [ADR-002](docs/adr/002-vector-store-hybrid-search-and-reranking.md), and [docs/flows.md](docs/flows.md#3-retrieval--sanitization-retrieval--c3-c4-p3) |
| `C4` | Strict tenant isolation (API auth/header, mandatory SQL `tenant_id` filter + `FORCE RLS`, `mock_api` enforcement) | `retrieval/`, `app/`, `mock_api/` | `[x]` | Verified across `app/auth.py` (`resolve_tenant_context`, `verify_body_tenant`), `PostgresSessionStore` SQL + `FORCE RLS`, `PGVectorStoreAdapter` SQL + `FORCE RLS` + `enforce_tenant_filter=False` failure proof, and `mock_api` (`111 passed`) |
| `C5` | Grounded answers with source citations; explicit abstention when context does not support an answer | `rag/`, `prompts/`, `retrieval/` | `[x]` | Verified via `rag/service.py` (`RAGChatService`, `_build_grounded_citations(..., allow_fallback=not abstained)`), `rag/models.py` (`GroundedAnswerOutput.cited_chunk_ids`), `prompts/manager.py` (`prompts/v1/`), and `gateway/pricing.py` (`PricingCalculator` / `LLMUsage.cost_usd`) in `pytest -q` (`111 passed, 7 skipped`) + live Gemini LLM tests (`3 passed`) |
| `C6` | Per-session conversation memory bounded at `20` messages or `5,000` tokens (incl. `summary`); compacts `50%` of unpinned turns (`SESSION_SUMMARY_MAX_TOKENS=600`) via `gateway/` while preserving `pinned=True` turns | `memory/`, `prompts/`, `gateway/`, Postgres | `[x]` | Verified via `memory/` (`SessionMemoryManager`, `PostgresSessionStore`, `InMemorySessionStore`, `TiktokenCounter`), `prompts/manager.py`, and `gateway/llm/` (`LLMProviderManager` + `PricingCalculator`) in `pytest -q` (`111 passed`) and [docs/flows.md](docs/flows.md#4-llm-gateway-session-memory--rag-chat-flows-gatewayllm-gatewaypricingpy-memory-prompts-rag--c5-c6) |
| `C7` | Streaming responses over Server-Sent Events (`text/event-stream`) | `app/`, `rag/` | `[x]` | Verified via `POST /chat` (`stream=true`), `rag/service.py` (`stream_answer` with `_split_clean_stream_text`, `_extract_stream_citations_trailer`, `citations` in `event: done`), `app/sse_client.py`, and `app/static/app.js` in `pytest -q` (`111 passed`) + live stream test |

---

## Tier 2: Agentic Behaviour (`A1`–`A7`)

| ID | Requirement | Component | Status | Verification Evidence |
|---|---|---|---|---|
| `A1` | MCP server (`mcp_server/`) exposing `get_ticket`, `get_order_status`, `draft_refund` backed by `mock_api` | `mcp_server/` | `[x]` | Verified via `mcp_server/` (`MCPServer` from `mcp` SDK + `MockAPIClient` + `MCPToolClient`) in `tests/unit/mcp_server/test_mcp_server_and_args.py` (discovery + `get_ticket`, `get_order_status`, `draft_refund`, C4 `403` isolation) |
| `A2` | Plain Python async agent loop choosing KB vs tools with hard caps on steps, tokens, and wall-clock time | `agent/` | `[x]` | Verified via `AgentRuntime` (`agent/runtime.py`) & `core/config.py` (`MAX_AGENT_STEPS=6`, `MAX_TOKENS_PER_REQUEST=12000`, `MAX_WALL_CLOCK_SECONDS=30.0`) in `tests/unit/agent/test_agent_planner_and_loop.py` (`cap_exceeded` for steps, tokens, wall_clock) |
| `A3` | Inspectable multi-step planner (`ExecutionPlan` logged before execution) | `agent/` | `[x]` | Verified via `AgentPlanner` (`agent/planner.py`) & `prompts/v1/agent_planner/` emitting `agent_plan_created` before any `ACT` step executes (`test_agent_planner_logs_execution_plan_before_act_steps`) |
| `A4` | Human approval before state-changing tool calls (`draft_refund`); pause returns helpful answer + human-review notice; atomic resume returns decision + description to session + idempotency | `agent/approvals/`, `app/` | `[x]` | Verified via `tests/unit/agent/test_approvals.py` & `tests/unit/app/test_agent_chat_and_approvals_api.py` (`ApprovalService`, atomic claim + `404`/`409` concurrency & cross-tenant isolation, `idempotency_key=approval_id`, `pinned=True` session persistence on approve/reject, SSE `approval_required`) and [docs/flows.md](docs/flows.md#6-human-in-the-loop-approval-pause--resume-agentapprovals-approutesapprovalspy--a4) |
| `A5` | Reflection/verifier step checking draft against retrieved evidence with bounded revisions | `agent/`, `prompts/` | `[x]` | Verified via `tests/unit/agent/test_reflector.py` (`EvidenceReflector`, `ReflectionVerdict`, `ReflectionTrace`, bounded `max_reflection_revisions=2`, `should_abstain` fallback clearing, `AgentRuntime` trace integration) and [docs/flows.md](docs/flows.md#5-agent-runtime-mcp-resilience--evidence-reflection-agent-mcp_server--a1-a2-a3-a5-a6-a7) |
| `A6` | Graceful tool failure handling: timeouts, retries with backoff, clear fallback message | `agent/`, `mcp_server/` | `[x]` | Verified via `tests/unit/mcp_server/test_mcp_retry_and_fault_fallback.py` (`RetryPolicy` + `execute_with_retry` backoff on transient `503`/`504`, fail-fast on `403`, `ToolTimeoutError`, and non-crashing agent fallback) |
| `A7` | Structured Pydantic v2 outputs for tool arguments validated before execution | `agent/`, `mcp_server/` | `[x]` | Verified via `GetTicketArgs`, `GetOrderStatusArgs`, `DraftRefundArgs`, `validate_tool_arguments` (`extra="forbid"`, finite positive `amount_usd`, slug/ID sanitization, tenant mismatch rejection) in `test_mcp_server_and_args.py` & `test_agent_planner_and_loop.py` |

---

## Tier 3: Production Readiness (`P1`–`P8`)

| ID | Requirement | Component | Status | Verification Evidence |
|---|---|---|---|---|
| `P1` | Evaluation harness (`>= 40` tagged cases, 5 code graders + 1 calibrated LLM judge, 3 trials, 95% CIs, v1 vs v2 comparison) | `eval/` | `[x]` | Live run executed (`2026-12-23T10:20:11Z`, Postgres + pgvector + Gemini + `mock_api`): `46` cases x `3` trials (`276` trial evaluations), `22`-sample calibration `kappa=1.000` (`100.0%` agreement), V1 `87.7%` -> V2 `97.1%` (delta `+0.094`, 95% Wilson & paired bootstrap CIs), `$0.312058 USD` recorded in [eval/REPORT.md](eval/REPORT.md) + [ADR-006](docs/adr/006-evaluation-and-judge-calibration.md) |
| `P2` | Guardrails: input checks, output checks (PII, policy), non-over-eager refusal behavior | `guardrails/`, `app/` | `[x]` | Verified via `tests/unit/guardrails/test_guardrails_and_sanitization.py` & `tests/unit/app/test_rate_limit_guardrails_and_traces_api.py` (blocks jailbreaks/extraction/tenant-bypass/length without false-refusing benign queries; redacts secrets & PII in JSON & SSE) |
| `P3` | Security: prompt injection defense (retrieved docs & tool output), least-privilege tools, secrets handling, threat model | `guardrails/`, `retrieval/`, `agent/`, `SECURITY.md` | `[x]` | Verified via retrieval/tool sanitization (`retrieval/sanitizer.py`, `agent/synthesizer.py`, `guardrails/input.py`, `guardrails/output.py`) and updated threat model in [SECURITY.md](SECURITY.md) |
| `P4` | Observability: structured JSON logs + traces (`request_id`, `tenant_id`, `model`, `tokens`, `latency_ms`, `cost_usd`) | `gateway/`, `app/` | `[x]` | Verified via `gateway/observability.py`, `gateway/traces.py` (`PostgresTraceStore` RLS / `InMemoryTraceStore` + `export_traces_jsonl`), and tenant-scoped `GET /traces` |
| `P5` | Reliability: timeouts, jittered retries, circuit breaker + local lightweight fallback model (`Ollama`), per-tenant rate limit | `gateway/`, `app/` | `[x]` | Verified via `tests/unit/gateway/test_ollama_circuit_breaker_and_budgets.py` & `tests/unit/app/test_rate_limit_guardrails_and_traces_api.py` (`OllamaLLMProvider`, `CircuitBreaker`, `TenantRateLimiter` HTTP `429` + `Retry-After`) |
| `P6` | Cost control: caching/batching, per-request & daily budgets, 100k req/month cost estimate | `gateway/`, `docs/design.md` | `[x]` | Verified via `BudgetTracker` (`max_request_budget_usd`, `tenant_daily_budget_usd`, `daily_spend_cap_usd`, optional `project_spend_hard_cap_usd=None` default), `GET /budgets`, `PricingCalculator`, and cost model in [docs/design.md](docs/design.md) |
| `P7` | Deployment: Dockerfile, `docker-compose.yml` clean-clone stack, health checks, green CI (tests + evals on PR) | `Dockerfile`, `docker-compose.yml`, `.github/` | `[x]` | Verified `Dockerfile`, `docker-compose.yml` (`postgres`, `mock_api`, `app`, `ollama` fallback profile, `docker compose config -q`), and `.github/workflows/ci.yml` (`ruff`, `mypy`, `pytest`, offline `eval` smoke) |
| `P8` | One-page cloud deployment plan in `docs/design.md` | `docs/design.md` | `[x]` | Verified one-page GCP reference deployment plan (`Cloud Run`, `Cloud SQL` PostgreSQL 16 + `pgvector`, private VPC, Workload Identity IAM, `Secret Manager`, monitoring, and monthly run-rate breakdown) in [docs/design.md](docs/design.md#6-cloud-deployment-plan-p8--google-cloud-reference-topology) |

---

## Selected Bonus Features (Implemented Alongside Affected Tiers)

*(Only explicitly selected bonus features are built, integrated directly into the tier/milestone they affect. Unselected bonus options remain out of scope unless explicitly confirmed.)*

| Bonus Feature | Affected Tier / Milestone | Status | Notes |
|---|---|---|---|
| **Small Web UI (`GET /`)** | Tier 1 (`M4`) | `[x]` | Verified vanilla HTML/JS UI (`app/main.py`, `app/static/index.html`, `app/static/app.js`, `app/static/styles.css`) for tenant chat, SSE, citations, session history & HITL controls ([ADR-008](docs/adr/008-small-web-ui.md)) |
| **Second Model Provider Behind an Adapter (`Ollama` local chat fallback)** | Tier 3 (`P5` / `M7`) | `[x]` | Verified `OllamaLLMProvider` (`gateway/llm/ollama_provider.py`) integrated with `CircuitBreaker` & `LLMProviderManager` ([ADR-007](docs/adr/007-llm-gateway-models-and-guardrails.md)) |
| **LLM Gateway with Per-Tenant Budgets** | Tier 3 (`P6` / `M7`) | `[x]` | Verified `BudgetTracker` per-request, per-tenant daily, global daily & hard cumulative spend enforcement + `GET /budgets` |
| *Other Optional Bonuses (Billing/Technical Multi-Agent Routing, Red-Team Report, Live Cloud Deploy)* | `TBD` | *Not Selected* | Excluded unless explicitly confirmed for inclusion in an affected tier |

---

## Core Deliverables

| Item | Location | Status | Notes |
|---|---|---|---|
| Starter Bundle (`kb/`, `tickets.json`, `orders.json`, `mock_api/`, `questions.csv`) | `kb/`, `mock_api/`, `questions.csv` | `[x]` | 60 docs (40 MD / 20 PDF), `tickets.json`, `orders.json`, `questions.csv` (`46` tagged cases including `pii_and_refusal`), `mock_api/` |
| Architecture, Detailed Design & Flows | [docs/design.md](docs/design.md), [docs/flows.md](docs/flows.md) | `[x]` | Detailed 3-layer design (`docs/design.md` Sections 1–5), `P8` GCP Cloud Plan (`docs/design.md` Section 6), and reality-verified Mermaid flows (`M3`–`M8`) in `docs/flows.md` |
| ADRs (`001`–`008`) | [docs/adr/](docs/adr/) | `[x]` | Confirmed (`001`–`008`) |
| Business Rules | [docs/BUSINESS_RULES.md](docs/BUSINESS_RULES.md) | `[x]` | Confirmed |
| Security Threat Model | [SECURITY.md](SECURITY.md) | `[x]` | Verified threat model controls against unit/API test suites (`guardrails/`, `retrieval/`, `gateway/`, `agent/`, `app/`) |
| Evaluation Report | [eval/REPORT.md](eval/REPORT.md) | `[x]` | Populated via live PostgreSQL + pgvector + Gemini + `mock_api` execution (`2026-12-23T10:20:11Z`: `46` cases x `3` trials, `22`-sample calibration `kappa=1.000`, V1 `87.7%` -> V2 `97.1%`, `$0.312058 USD`) |
| AI Usage Log & Project README | [AI_USAGE.md](AI_USAGE.md), [README.md](README.md) | `[x]` | Updated with verified architecture, quickstart commands, evaluation usage, and observed spend |

---

## Open Decisions & Active Risks
- **Post-Hardening Evaluation Refresh:** Run `make eval` against a running Docker Compose (`postgres` + `mock_api`) stack with Gemini API credentials when ready to overwrite the `2026-12-23` snapshot in `eval/REPORT.md` with post-fix metrics.
- **Active Risks:**
  1. Docling PDF layout/table parsing fidelity and dependency/runtime footprint (must preserve multi-column tables/headers accurately while keeping container build size and parse latency bounded).
  2. Model API budget (`< $25`) during repeated `make eval` runs (`>= 40` cases × 3 trials × 2 versions); mitigated via `gemini-3.5-flash-lite` default + embedding batching/caching.
  3. Local Ollama fallback latency/availability in CI vs Docker Compose (CI tests the fallback adapter cleanly via local/mocked endpoint without requiring GPU).
