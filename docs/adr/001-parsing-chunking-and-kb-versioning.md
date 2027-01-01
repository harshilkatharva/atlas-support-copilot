# ADR-001: Parsing, Chunking Strategy & KB Versioning

- **Status:** Accepted (Amended — Docling & tiktoken Replacement)
- **Date:** 2026-12-09
- **Last Updated:** 2027-01-01
- **Requirements Covered:** `C2`, `C5` (messy PDFs & outdated policies)

## Context
The Atlas knowledge base contains ~60 Markdown and PDF documents across 4 tenants (`acme`, `globex`, `initech`, `soylent`). Real-world traps are present: outdated policy versions (`v1.0` superseded by `v2.0`), overlapping content across runbooks/FAQs, and messy PDF formatting (multi-column layouts, headers/footers, tables). Ingested chunks must support accurate section-level citations (`C5`) and filter or rank active policies over superseded ones.

## Decision
1. **Document Parsing (`LlamaIndex`):**
   - Use **LlamaIndex** (`llama-index-core` + `llama-index-readers-file` with `PyMuPDFReader` / `fitz` for PDFs) to parse both `.md` and `.pdf` documents cleanly while automatically extracting structural metadata (`file_name`, `file_path`, `page_label`, `header_path`).
   - Run a normalization pass to strip repeated page headers/footers, normalize whitespace/broken line wraps in messy PDFs, and preserve Markdown/extracted tables.
2. **Metadata & Auto-Extraction Contract:**
   - Auto-derive `tenant` from `kb/<tenant>/...` path when omitted, and parse YAML frontmatter (Markdown) or page-1 metadata block / PDF document properties for:
     - `tenant` (`acme` | `globex` | `initech` | `soylent`)
     - `doc_id`, `title`, `doc_type` (`refund_policy` | `sla_terms` | `runbook` | `faq` | `release_notes`)
     - `version`, `effective_date`, `status` (`active` | `superseded`), `supersedes`
3. **Structure-Aware Chunking:**
   - Use LlamaIndex `MarkdownNodeParser` (splitting on heading hierarchy `H1`/`H2`/`H3`) followed by `SentenceSplitter` (`chunk_size=450` tokens, `chunk_overlap=60` tokens via `tiktoken`) for oversized sections.
   - Prepend a compact breadcrumb prefix to each embedded chunk: `[title > section | version | effective_date | status]`.
4. **Embeddings:**
   - Embed chunks through `gateway/` using the configured Gemini embedding model (`EMBEDDING_MODEL` in `.env`, e.g., `gemini-embedding-001`), batched for cost/throughput efficiency (`P6`). No local embedding fallback is used (preventing mixed embedding vector spaces).

## Alternatives Considered
- **Fixed-size character/token sliding window (`pypdf` raw text):** Simpler, but breaks tables/policy clauses mid-rule, loses heading context for citations (`C5`), and struggles with messy multi-column PDFs.
- **Docling / heavy OCR pipeline (deferred to production):** High layout fidelity, unified multi-format parsing, and OCR support, but pulls multi-GB PyTorch/OCR dependencies unnecessary for the lightweight local Docker build targeting known born-digital `.md` and `.pdf` files.
- **LLM semantic chunking:** Extra ingest token spend and inconsistent chunk boundaries.

## Consequences
- **Positive:** Preserves exact `section` and `version` citations (`C5`), leverages LlamaIndex auto-extracted metadata, keeps Docker builds lightweight, and prevents outdated `v1` policies from overriding `v2` policies.
- **Negative:** Requires consistent metadata header blocks in the starter PDFs (handled in the starter bundle contract) and targets born-digital `.md` / known-format `.pdf` files without OCR or arbitrary multi-format parsing (documented as an explicit gap in `SECURITY.md` and planned for production via `Docling`).

## Update / Amendment (`Docling` + `tiktoken` Replacement of LlamaIndex)
- **Amendment Date:** 2026-12-11 (implementation details synced 2027-01-01)
- **Status of Prior Decision:** The original `2026-12-09` LlamaIndex design above is preserved for historical context and superseded by the `Docling` + `tiktoken` pipeline described below.

### Why LlamaIndex Was Replaced
1. **Messy PDF Layout & Table Fidelity:** `PyMuPDFReader` combined with custom regex line-unwrapping struggled on multi-column PDFs and complex policy tables. `Docling` (`DocumentConverter`) reconstructs layout-aware Markdown (`export_to_markdown()`) and handles tables, columns, and OCR cleanly without brittle unwrapping heuristics.
2. **Unified Document Model & Structural Chunking:** Chaining LlamaIndex `FlatReader` / `PyMuPDFReader` -> `MarkdownNodeParser` -> `SentenceSplitter` required maintaining separate Markdown and PDF normalization paths before tokenization. `Docling` `DocumentConverter` + `HybridChunker` (`merge_peers=True`) processes both `.md` (`InputFormat.MD`) and `.pdf` through a single `DoclingDocument` model, extracting heading paths (`dl_chunk.meta.headings`) and bounding chunks within exact token limits without splitting tables or rules mid-clause.
3. **Dependency Weight & Runtime Stability:** Removing `llama-index-core` and `llama-index-readers-file` eliminates heavy transitive LlamaIndex packages and runtime NLTK `punkt` download failures inside `SentenceSplitter`. Chunk sizing now uses `tiktoken` (`cl100k_base`) directly via `OpenAITokenizer`, alongside lightweight `PyYAML` (Markdown frontmatter) and `pymupdf` (solely for PDF `subject`/`title` document properties).
4. **Optional Packaging & Future Multi-Format Readiness:** Isolating `docling`, `tiktoken`, and `sentence-transformers` inside `[project.optional-dependencies] rag` (`pyproject.toml`) keeps core dependencies lean while placing `ingest/parser.py` on a single converter abstraction ready to expand beyond `.md` and `.pdf` (e.g., `.docx`, `.pptx`, `.html`, images) once upload scanning is added.

### Current Implementation Contract (`ingest/` & `retrieval/pgvector_store.py`)
1. **Discovery & Parsing (`ingest/parser.py`):**
   - `discover_kb_files()` currently scopes ingestion to `SUPPORTED_EXTENSIONS = {".md", ".pdf"}` per tenant (`tenant_id="all"` or single slug; empty `tenant_id` raises `TenantIsolationError`).
   - Uses a `@lru_cache(maxsize=1)` `DocumentConverter` (`_get_converter()`).
   - For `.md`: parses YAML frontmatter via `PyYAML`, temporarily escapes HTML comments (`<!--` / `-->`) around `convert_string(..., format=InputFormat.MD)` so embedded comment fixtures survive Docling parsing, then unescapes `export_to_markdown()`.
   - For `.pdf`: extracts `pymupdf` `subject` (`;`-separated `key=value` pairs) and `title` properties, runs `DocumentConverter.convert()`, strips `Northwind Cloud Confidential ... Page X of Y` banners and leading page-1 `key: value` metadata blocks, and prepends `# {title}` when absent.
   - Derives `tenant_id` (`raw_meta` -> `tenant_hint` -> `path.parent.name`, raising `TenantIsolationError` if missing/invalid), falls back `title` to first `# H1` or `path.stem`, and computes raw-file SHA-256 `content_hash` on `ParsedDocument`.
2. **Structure- & Token-Aware Chunking (`ingest/chunker.py`):**
   - Uses `Docling` `HybridChunker(tokenizer=OpenAITokenizer(tiktoken.get_encoding("cl100k_base"), max_tokens=max(64, chunk_size - base_prefix_tokens - 16)), merge_peers=True)` over a cached Markdown-only `DocumentConverter(allowed_formats=[InputFormat.MD])`.
   - `INGEST_CHUNK_SIZE=450` and `INGEST_CHUNK_OVERLAP=60` (`core/config.py`) remain validated (`0 <= chunk_overlap < chunk_size`) for interface compatibility, while `HybridChunker` splits at structural boundaries without sliding token overlap.
   - Prepends `[title > section | v{version} | {effective_date} | {status}]` breadcrumbs (`"Overview"` fallback when section is empty or matches `title`), emits deterministic IDs (`f"{doc.tenant_id}:{doc.doc_id}:{chunk_idx}"`), and hashes `enriched_content` for chunk `content_hash`.
3. **Idempotent Pipeline, Embeddings & Versioning (`ingest/pipeline.py`, `ingest/cli.py`, `retrieval/pgvector_store.py`):**
   - `IngestionPipeline.ingest_directory(..., force_reindex=False)` checks `store.get_document_hash(doc.tenant_id, doc.doc_id)` against the raw SHA-256 `content_hash` and skips unchanged files unless `force_reindex=True`.
   - Embeds in batches (`INGEST_EMBEDDING_BATCH_SIZE=32`, `EMBEDDING_DIMENSIONS=768`, `EMBEDDING_CACHE_SIZE=512`) through `gateway/embedding.py` (Gemini embeddings only, no local embedding fallback).
   - `PGVectorStoreAdapter.upsert_document_and_chunks` stores version metadata (`version`, `effective_date`, `status` `active | superseded`, `supersedes`, `content_hash`) in `kb_documents` (PK `(tenant_id, doc_id)`) and chunks in `kb_chunks` (`ON DELETE CASCADE`, HNSW `vector(768)`, generated `tsvector` GIN, and forced Postgres RLS policies). `ingest/cli.py` optionally separates `DATABASE_ADMIN_URL` schema setup from runtime `DATABASE_URL` ingestion.

### Amended Consequences
- **Positive:** Preserves multi-column PDF layout/tables cleanly, eliminates `llama-index` + NLTK runtime overhead, enforces exact `tiktoken` chunk budgets including breadcrumb headers, and provides idempotent `content_hash` skip/upsert behavior with SQL + RLS tenant isolation.
- **Negative / Trade-Offs:** `docling` increases container image footprint and initial converter load time (mitigated via `@lru_cache` singletons and optional `[rag]` dependency group), and `discover_kb_files()` intentionally remains scoped to `.md` and `.pdf` until pre-ingest malware scanning is added for arbitrary user uploads (`SECURITY.md`).
