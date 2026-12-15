"""Multi-format knowledge base parser powered by Docling."""

from __future__ import annotations

import hashlib
import html
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import pymupdf
import yaml
from docling.datamodel.base_models import InputFormat
from docling.document_converter import DocumentConverter

from gateway.exceptions import IngestionError, TenantIsolationError

from .models import ParsedDocument

SUPPORTED_EXTENSIONS = {".md", ".pdf"}

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n?", re.DOTALL)
_PAGE_BANNER_RE = re.compile(
    r"^\s*(?:Northwind Cloud Confidential\s*-\s*.*?\bPage\s+\d+\s+of\s+\d+|Page\s+\d+\s+of\s+\d+)\s*$",
    re.IGNORECASE,
)
_META_KEYS = (
    "tenant",
    "tenant_id",
    "doc_id",
    "title",
    "doc_type",
    "version",
    "effective_date",
    "status",
    "supersedes",
)
_META_KEY_PATTERN = "|".join(_META_KEYS)
_KV_START_RE = re.compile(rf"^(?:{_META_KEY_PATTERN})\s*:", re.IGNORECASE)
_INLINE_KV_RE = re.compile(
    rf"\b({_META_KEY_PATTERN})\s*:\s*(.+?)(?=\s+\b(?:{_META_KEY_PATTERN})\s*:|$)",
    re.IGNORECASE,
)


@lru_cache(maxsize=1)
def _get_converter() -> DocumentConverter:
    """Return a cached Docling DocumentConverter instance."""
    return DocumentConverter()


def discover_kb_files(kb_dir: Path, tenant_id: str = "all") -> list[Path]:
    """Discover supported KB files under kb_dir for one tenant or all tenants."""
    root = Path(kb_dir)
    if not root.exists() or not root.is_dir():
        raise IngestionError(f"Knowledge base directory does not exist: {root}")

    clean_tenant = tenant_id.strip() if isinstance(tenant_id, str) else ""
    if not clean_tenant:
        raise TenantIsolationError("tenant_id cannot be empty during KB discovery.")

    target_dir = root if clean_tenant.lower() == "all" else (root / clean_tenant)
    if not target_dir.exists() or not target_dir.is_dir():
        raise IngestionError(f"Tenant KB directory does not exist: {target_dir}")

    return sorted(
        p for p in target_dir.rglob("*") if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS
    )


def _normalize_status(value: Any) -> Literal["active", "superseded"]:
    return "superseded" if str(value or "").strip().lower() == "superseded" else "active"


def _parse_pdf_subject(subject: str) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for part in subject.split(";"):
        if "=" in part:
            key, val = part.split("=", 1)
            if key.strip() and val.strip():
                parsed[key.strip().lower()] = val.strip()
    return parsed


def _export_docling_markdown(file_path: Path) -> tuple[str, dict[str, Any]]:
    """Convert any Docling-supported document to clean Markdown + extracted metadata."""
    suffix = file_path.suffix.lower()
    meta: dict[str, Any] = {}

    if suffix == ".md":
        raw_text = file_path.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n")
        fm_match = _FRONTMATTER_RE.match(raw_text)
        body_input = raw_text
        if fm_match:
            loaded = yaml.safe_load(fm_match.group(1))
            if isinstance(loaded, dict):
                meta = {str(k).lower(): v for k, v in loaded.items()}
            body_input = raw_text[fm_match.end() :]
        # Preserve embedded HTML comments through Docling's Markdown parser
        safe_md = body_input.replace("<!--", "&lt;!--").replace("-->", "--&gt;")
        result = _get_converter().convert_string(safe_md, format=InputFormat.MD)
    else:
        if suffix == ".pdf":
            with pymupdf.open(file_path) as pdf_doc:  # type: ignore[no-untyped-call]
                pdf_props = dict(pdf_doc.metadata or {})
            if pdf_props.get("subject"):
                meta.update(_parse_pdf_subject(str(pdf_props["subject"])))
            if pdf_props.get("title"):
                meta.setdefault("title", str(pdf_props["title"]).strip())
        result = _get_converter().convert(str(file_path))

    raw_md = html.unescape(result.document.export_to_markdown()).replace(r"\_", "_")

    body_lines: list[str] = []
    in_header_block = suffix != ".md"
    skipped_open_fence = False
    for line in raw_md.replace("\r\n", "\n").splitlines():
        stripped = line.strip()
        if _PAGE_BANNER_RE.match(stripped):
            continue
        if in_header_block:
            if not stripped:
                continue
            if stripped in {"```", "~~~"}:
                if not skipped_open_fence:
                    skipped_open_fence = True
                    continue
                in_header_block = False
                continue
            if _KV_START_RE.match(stripped):
                matches = list(_INLINE_KV_RE.finditer(stripped))
                if matches:
                    for kv_match in matches:
                        meta[kv_match.group(1).lower()] = kv_match.group(2).strip().strip("'\"")
                    continue
            in_header_block = False
        body_lines.append(line)

    body = re.sub(r"\n{3,}", "\n\n", "\n".join(body_lines)).strip()
    title = str(meta.get("title") or "").strip()
    if title and body and not body.lstrip().startswith("# "):
        body = f"# {title}\n\n{body}"
    return body, meta


def parse_document(file_path: Path, tenant_hint: str | None = None) -> ParsedDocument:
    """Parse a KB document with Docling into a normalized ParsedDocument."""
    path = Path(file_path)
    if not path.exists() or not path.is_file():
        raise IngestionError(f"Document file does not exist: {path}")

    suffix = path.suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        raise IngestionError(f"Unsupported document extension '{suffix}' for {path}")

    try:
        raw_bytes = path.read_bytes()
    except OSError as err:
        raise IngestionError(f"Failed to read document {path}: {err}") from err

    if not raw_bytes.strip():
        raise IngestionError(f"Document file is empty: {path}")

    content_hash = hashlib.sha256(raw_bytes).hexdigest()

    try:
        body, raw_meta = _export_docling_markdown(path)
    except IngestionError:
        raise
    except Exception as err:
        raise IngestionError(f"Failed to parse {path}: {err}") from err

    if not body.strip():
        raise IngestionError(f"Parsed document body is empty for {path}")

    derived_tenant = (
        str(raw_meta.get("tenant") or raw_meta.get("tenant_id") or tenant_hint or path.parent.name)
        .strip()
        .lower()
    )
    if not derived_tenant or " " in derived_tenant or ":" in derived_tenant:
        fallback_tenant = (tenant_hint or path.parent.name).strip().lower()
        derived_tenant = fallback_tenant
    if not derived_tenant:
        raise TenantIsolationError(f"Could not determine tenant_id for document: {path}")

    doc_id = str(raw_meta.get("doc_id") or path.stem).strip()
    title = str(raw_meta.get("title") or "").strip()
    if not title:
        heading_match = re.search(r"^#\s+(.+)$", body, flags=re.MULTILINE)
        title = heading_match.group(1).strip() if heading_match else path.stem

    supersedes_raw = raw_meta.get("supersedes")
    return ParsedDocument(
        doc_id=doc_id,
        tenant_id=derived_tenant,
        title=title,
        doc_type=str(raw_meta.get("doc_type") or "").strip(),
        source_path=str(path),
        version=str(raw_meta.get("version") or "1.0").strip(),
        effective_date=str(raw_meta.get("effective_date") or "").strip(),
        status=_normalize_status(raw_meta.get("status", "active")),
        supersedes=str(supersedes_raw).strip() if supersedes_raw else None,
        content=body,
        content_hash=content_hash,
        metadata={
            "file_name": path.name,
            "file_ext": suffix,
            **{str(k): v for k, v in raw_meta.items()},
        },
    )


__all__ = [
    "discover_kb_files",
    "parse_document",
]
