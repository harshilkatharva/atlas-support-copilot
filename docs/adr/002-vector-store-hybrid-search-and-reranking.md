# ADR-002: Vector Store, Hybrid Search & Reranking

- **Status:** Accepted (User Confirmed)
- **Date:** 2026-12-09
- **Requirements Covered:** `C3`, `C4`, Ground Rules (Postgres + pgvector default)

## Context
Atlas needs fast, high-recall retrieval combining semantic similarity (paraphrased support questions) with exact keyword matching (error codes, order/plan names, SLA tiers, policy IDs), followed by precision reranking, while guaranteeing strict SQL-level tenant isolation in a single local Compose stack.

## Decision
1. **Primary Store (`PostgreSQL 16` + `pgvector`):**
   - Store documents (`kb_documents`), chunks (`kb_chunks`), sessions (`sessions`, `messages`), approval checkpoints (`approval_requests`), and traces (`request_traces`) in a single `PostgreSQL 16` instance with `pgvector` (`psycopg` async + `pgvector` Python adapter).
   - Index `embedding vector(N)` with `HNSW` (`vector_cosine_ops`) and `tsv tsvector` with `GIN`.
2. **Hybrid Search + Reciprocal Rank Fusion (RRF):**
   - Execute two **tenant-filtered** SQL queries (`WHERE tenant_id = :tenant_id`):
     - Top-`K` dense vector cosine similarity candidates (`pgvector`).
     - Top-`K` lexical candidates (`tsvector` + `websearch_to_tsquery`).
   - Combine results using RRF (`score = sum(1 / (k + rank_i))`, `k = 60`), applying a configurable precedence boost for `status = 'active'` over `status = 'superseded'`.
3. **Pluggable Reranker (`RerankerProtocol`):**
   - Define a clean `RerankerProtocol` interface in `retrieval/reranker.py` controlled by `RERANKER_PROVIDER` in config:
     - **Default (`local`):** Lightweight local cross-encoder via `sentence-transformers` (`RERANKER_MODEL=cross-encoder/ms-marco-MiniLM-L-6-v2` in `.env`, ~85 MB CPU footprint, zero extra API token cost).
     - **Future/Swappable (`gateway`):** `GatewayLLMReranker` calling `gateway/` for listwise/pointwise LLM reranking without changing retrieval callers.

## Alternatives Considered
- **Separate vector database (Qdrant / Chroma) + in-memory BM25:** Adds an extra stateful container, splits transactional state from Postgres sessions/approvals, and weakens atomic tenant isolation.
- **LLM-only reranking by default:** Avoids `sentence-transformers` image size, but adds ~200–600ms latency and per-query token cost on every search (especially across `eval/` repeated trials).

## Consequences
- **Positive:** Single stateful database container, atomic SQL tenant isolation, strong exact + semantic recall, zero reranker token cost in default mode, and clean future extensibility to `gateway/` reranking.
- **Negative:** Requires loading the lightweight cross-encoder model into memory (~200–350 MB RAM) on API startup (mitigated by lazy/cached singleton loading and health-check readiness gating).
