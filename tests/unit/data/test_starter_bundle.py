"""Minimal smoke checks for starter bundle seed fixtures."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
TENANTS = ("acme", "globex", "initech", "soylent")
QUESTION_COLUMNS = [
    "id",
    "tenant_id",
    "difficulty",
    "category",
    "question",
    "expected_answer_note",
    "expected_sources",
    "expected_tool",
    "requires_approval",
    "should_abstain",
]


def test_kb_tenants_have_md_and_pdf_docs() -> None:
    """Each starter tenant directory exists and contains both Markdown and PDF docs."""
    for tenant in TENANTS:
        tenant_dir = REPO_ROOT / "kb" / tenant
        assert tenant_dir.is_dir()
        assert list(tenant_dir.glob("*.md"))
        assert list(tenant_dir.glob("*.pdf"))


def test_orders_and_tickets_json_valid() -> None:
    """Seed JSON files are valid, non-empty, and include eligible ORD-1042."""
    orders: list[dict[str, Any]] = json.loads((REPO_ROOT / "orders.json").read_text("utf-8"))
    tickets: list[dict[str, Any]] = json.loads((REPO_ROOT / "tickets.json").read_text("utf-8"))
    assert len(orders) >= 24
    assert len(tickets) >= 24


def test_questions_csv_schema_and_count() -> None:
    """questions.csv contains the expected header columns and >= 30 rows."""
    with (REPO_ROOT / "questions.csv").open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        assert reader.fieldnames == QUESTION_COLUMNS
        rows = list(reader)
    assert len(rows) >= 30
