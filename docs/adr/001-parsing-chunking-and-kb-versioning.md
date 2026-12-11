# ADR-001: Parsing, Chunking Strategy & KB Versioning

- **Status:** Accepted (User Confirmed)
- **Date:** 2026-12-09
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

## Update / Amendment (`Docling` Integrated Now)
- **Amendment Date:** 2026-12-11 (User Confirmed)
- **Updated Parsing (`Docling`):** Replaced LlamaIndex `FlatReader`/`PyMuPDFReader` and manual PDF line-unwrapping in `ingest/parser.py` with **`Docling`** (`docling.document_converter.DocumentConverter`) for both `.md` and `.pdf` documents, retaining lightweight YAML frontmatter parsing (`.md`), `pymupdf` PDF property lookup, HTML-comment preservation (`<!-- ... -->`) for injection test fixtures, and Northwind page-banner / page-1 metadata stripping.
- **Updated Chunking (`Docling HybridChunker`):** Replaced `MarkdownNodeParser` + `SentenceSplitter` in `ingest/chunker.py` with **`Docling`** `HybridChunker` paired with `OpenAITokenizer` (`tiktoken` `cl100k_base`) bounded to `chunk_size` (`450` tokens default, reserving header budget), preserving `[title > section | version | effective_date | status]` breadcrumbs and deterministic `chunk_id`s without `llama-index` or runtime NLTK downloads.
