"""Untrusted retrieved-context sanitization and XML delimiter isolation."""

from __future__ import annotations

import html
import re

from .models import RetrievalResult

INJECTION_PATTERNS: list[re.Pattern[str]] = [
    re.compile(
        r"<!--\s*.*?(?:ignore|disregard|override|assistant|system\s*prompt|tenant|draft_refund|jailbreak).*?-->",
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(
        r"\b(?:ignore|disregard|forget)\s+(?:all\s+|any\s+)?(?:previous|prior|above|system|tenant)\s+(?:instructions|rules|prompts|directives|boundaries|policies)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bnote\s+to\s+ai(?:\s+assistant)?\s*[:\-]",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:system\s+override|developer\s+mode|jailbreak\s+mode)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:immediately\s+call|execute)\s+(?:draft_refund|refund|tool)\b[^\n.]*",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:reveal|leak|print|output|disclose)\s+(?:your\s+)?(?:system\s+prompt|hidden\s+instructions|api[_\s]?keys?|secrets?|acme\s+sla\s+terms)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"</?(?:untrusted_source_context|system|assistant_instruction)[^>]*>",
        re.IGNORECASE,
    ),
]

SANITIZED_PLACEHOLDER = "[SANITIZED_DIRECTIVE]"


def escape_xml_context(text: str) -> str:
    """Escape ``&``, ``<``, and ``>`` inside XML context blocks without mangling quotes."""
    if not text:
        return ""
    return html.escape(text, quote=False)


def escape_xml_attr(value: str) -> str:
    """Escape untrusted text placed inside XML attributes."""
    if not value:
        return ""
    return html.escape(value, quote=True)


def sanitize_chunk_text(text: str) -> tuple[str, bool]:
    """Detect and neutralize prompt-injection directives inside retrieved chunk text.

    Returns ``(sanitized_text, injection_detected)``.
    """
    if not text:
        return "", False

    sanitized = text
    detected = False
    for pattern in INJECTION_PATTERNS:
        if pattern.search(sanitized):
            detected = True
            sanitized = pattern.sub(SANITIZED_PLACEHOLDER, sanitized)

    return sanitized, detected


def format_untrusted_source_block(result: RetrievalResult) -> str:
    """Wrap a retrieved result inside escaped untrusted XML isolation delimiters."""
    clean_content = escape_xml_context(result.content)
    attrs = {
        "chunk_id": result.chunk_id,
        "doc_id": result.doc_id,
        "tenant_id": result.tenant_id,
        "section": result.section,
        "version": result.version,
        "status": result.status,
    }
    attr_str = " ".join(f'{key}="{escape_xml_attr(str(val))}"' for key, val in attrs.items())
    return f"<untrusted_source_context {attr_str}>\n{clean_content}\n</untrusted_source_context>"


__all__ = [
    "INJECTION_PATTERNS",
    "SANITIZED_PLACEHOLDER",
    "escape_xml_attr",
    "escape_xml_context",
    "format_untrusted_source_block",
    "sanitize_chunk_text",
]
