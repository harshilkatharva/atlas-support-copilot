# ADR-007: LLM Gateway, Model Routing, Guardrails & Observability

- **Status:** Accepted (User Confirmed)
- **Date:** 2026-12-09
- **Requirements Covered:** `P2`, `P3`, `P4`, `P5`, `P6`, Ground Rules (config-only models, `< $25` budget)

## Context
Atlas requires that **no component talks to model providers except `gateway/`**, model names must live strictly in config/environment variables, reliability controls (timeouts, jittered retries, circuit breaker/fallback model, per-tenant rate limits) must be implemented, total spend must remain under `$25`, and every request must have correlated structured logs and traces (`request_id`, model, tokens, latency, cost).

## Decision
1. **Single Model Choke Point (`gateway/`):**
   - All chat, planning, reflection, and judge calls route through `gateway/client.py` (`ModelGateway`).
   - **Primary Provider:** Google Gemini via the official `google-genai` SDK. Default models configured in `.env.example`:
     - `CHAT_MODEL=gemini-flash-lite-3.5`
     - `JUDGE_MODEL=gemini-flash-lite-3.1`
     - `EMBEDDING_MODEL=gemini-embedding-001`
   - **Chat Fallback Provider:** Lightweight local model via `Ollama` OpenAI-compatible HTTP endpoint (`httpx`, e.g., `FALLBACK_MODEL=qwen2.5:3b` or `llama3.2:3b` in `.env`), used automatically when Gemini trips the circuit breaker or times out after retries.
   - **Embeddings Policy & Modular Adapter (`gateway/embedding/`):** Embeddings use **only** the configured Gemini embedding model (`EMBEDDING_MODEL`), with **no local embedding fallback**, guaranteeing consistent vector geometry in `pgvector`. Implemented as the modular `gateway/embedding/` subpackage (`protocol.py`: `EmbeddingProvider`, `google_provider.py`: `GoogleEmbeddingProvider`, `manager.py`: `EmbeddingProviderManager` with `EmbeddingService` compatibility alias).
2. **Reliability & Cost Controls (`P5`, `P6`):**
   - `httpx` / SDK timeouts + exponential backoff with full jitter (`max_retries=3`).
   - Sliding-window circuit breaker (`failure_threshold`, `recovery_timeout_seconds`) triggering automatic fallback to `Ollama` for generation.
   - Per-tenant token-bucket / sliding-window rate limiter in `app/` (`TENANT_RPM_LIMIT`).
   - Embedding & response/retrieval caching where deterministic + per-request USD budget (`MAX_REQUEST_BUDGET_USD`) + cumulative project spend guard (`DAILY_SPEND_CAP_USD`, total `< $25`).
3. **Input/Output Guardrails & Injection Defense (`P2`, `P3`):**
   - **Input Guardrail:** Detects direct jailbreak/system-prompt extraction attempts and enforces max input length while avoiding over-eager refusal of benign billing/policy/security questions.
   - **Retrieved/Tool Context Sanitization:** Strips or neutralizes prompt-injection patterns inside KB chunks and `mock_api` fields, wrapping untrusted data in XML/delimiters with explicit system instructions to treat it as data only.
   - **Output Guardrail:** Regex/rule check for leaked secrets/API keys and unauthorized PII patterns prior to response delivery.
4. **Session Memory Compaction via Gateway (`C6`):**
   - Each `(tenant_id, session_id)` active conversation window is bounded at **`20` messages OR `5,000` tokens** (whichever threshold is reached first).
   - When either limit is hit, the oldest messages spanning the **first half of the token limit (`~2,500` tokens)** (or oldest half of messages if triggered by the `20`-message cap below `2,500` tokens) are summarized through `gateway/` (`ModelGateway`) into `session_summary` and truncated from active chat history, retaining the recent half.
5. **Observability (`P4`):**
   - `structlog` emits JSON logs carrying `request_id`, `tenant_id`, `session_id`, `step`, `status`.
   - `gateway/` and `agent/` persist span records (`request_traces` table + optional JSONL export) capturing `request_id`, `model`, `prompt_tokens`, `completion_tokens`, `latency_ms`, `cost_usd`, and fallback/error flags.

## Alternatives Considered
- **Direct SDK calls inside `agent/` and `eval/`:** Violates PDF Section 4 architecture and scatters retry, budget, and tracing logic.
- **Local embedding fallback on outage:** Rejected—mixing Gemini embeddings with a different local embedding space corrupts cosine retrieval in `pgvector`.

## Consequences
- **Positive:** Strict compliance with config-only models, clean provider swapping, resilient generation fallback, unified cost/token accounting, and complete request traceability.
- **Negative:** Requires running an `ollama` service in Docker Compose (or mocking the OpenAI-compatible fallback endpoint in lightweight CI runs).
