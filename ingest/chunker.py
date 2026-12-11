"""Docling HybridChunker-based structure- and token-aware chunking."""

from __future__ import annotations

import hashlib
import html
from functools import lru_cache

import tiktoken
from docling.datamodel.base_models import InputFormat
from docling.document_converter import DocumentConverter
from docling_core.transforms.chunker.hybrid_chunker import HybridChunker
from docling_core.transforms.chunker.tokenizer.openai import OpenAITokenizer

from retrieval.models import DocumentChunk

from .models import ParsedDocument


@lru_cache(maxsize=1)
def _get_markdown_converter() -> DocumentConverter:
    return DocumentConverter(allowed_formats=[InputFormat.MD])


@lru_cache(maxsize=1)
def _get_tiktoken_encoding() -> tiktoken.Encoding:
    return tiktoken.get_encoding("cl100k_base")


def _extract_section(headings: list[str] | None, doc_title: str) -> str:
    parts = [h.strip() for h in (headings or []) if h and h.strip()]
    if parts and doc_title and parts[0].lower() == doc_title.lower():
        parts = parts[1:]
    return " > ".join(parts) if parts else "Overview"


def _format_breadcrumb_prefix(doc: ParsedDocument, section: str) -> str:
    title_part = doc.title.strip() or doc.doc_id
    clean_section = section.strip()
    if not clean_section or clean_section.lower() == title_part.lower():
        clean_section = "Overview"
    label = f"{title_part} > {clean_section}"
    parts = [label]
    if doc.version:
        parts.append(f"v{doc.version}" if not doc.version.startswith("v") else doc.version)
    if doc.effective_date:
        parts.append(doc.effective_date)
    parts.append(doc.status)
    return f"[{' | '.join(parts)}]"


def chunk_document(
    doc: ParsedDocument,
    *,
    chunk_size: int = 450,
    chunk_overlap: int = 60,
) -> list[DocumentChunk]:
    """Split a ParsedDocument into heading-aware, token-bounded DocumentChunks using Docling."""
    if chunk_size <= 0:
        raise ValueError("chunk_size must be greater than 0.")
    if chunk_overlap < 0 or chunk_overlap >= chunk_size:
        raise ValueError("chunk_overlap must be >= 0 and < chunk_size.")

    encoding = _get_tiktoken_encoding()
    base_prefix_tokens = len(encoding.encode(_format_breadcrumb_prefix(doc, "Overview") + "\n"))
    max_chunk_tokens = max(64, chunk_size - base_prefix_tokens - 16)

    tokenizer = OpenAITokenizer(tokenizer=encoding, max_tokens=max_chunk_tokens)
    chunker = HybridChunker(tokenizer=tokenizer, merge_peers=True)

    safe_md = doc.content.replace("<!--", "&lt;!--").replace("-->", "--&gt;")
    dl_doc = _get_markdown_converter().convert_string(safe_md, format=InputFormat.MD).document

    chunks: list[DocumentChunk] = []
    for chunk_idx, dl_chunk in enumerate(chunker.chunk(dl_doc)):
        text = html.unescape(dl_chunk.text).strip()
        if not text:
            continue
        section = _extract_section(getattr(dl_chunk.meta, "headings", None), doc.title)
        prefix = _format_breadcrumb_prefix(doc, section)
        enriched_content = f"{prefix}\n{text}"
        chunks.append(
            DocumentChunk(
                chunk_id=f"{doc.tenant_id}:{doc.doc_id}:{chunk_idx}",
                doc_id=doc.doc_id,
                tenant_id=doc.tenant_id,
                source_path=doc.source_path,
                section=section,
                version=doc.version,
                effective_date=doc.effective_date,
                status=doc.status,
                doc_type=doc.doc_type,
                title=doc.title,
                content=enriched_content,
                content_hash=hashlib.sha256(enriched_content.encode("utf-8")).hexdigest(),
                chunk_index=chunk_idx,
                metadata={
                    "doc_type": doc.doc_type,
                    "title": doc.title,
                    "supersedes": doc.supersedes,
                },
            )
        )

    return chunks


__all__ = ["chunk_document"]
