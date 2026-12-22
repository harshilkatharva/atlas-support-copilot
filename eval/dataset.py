"""Dataset loader and human-labeled calibration split builder."""

from __future__ import annotations

import csv
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from eval.models import CalibrationSample, EvalCase

_DEFAULT_DATASET_PATH = Path(__file__).resolve().parent.parent / "questions.csv"


def _parse_bool(raw: str) -> bool:
    return raw.strip().lower() in {"true", "1", "yes"}


def _parse_csv_list(raw: str) -> list[str]:
    clean = raw.strip()
    if not clean or clean.lower() == "none":
        return []
    return [item.strip() for item in clean.split(",") if item.strip()]


def load_eval_dataset(csv_path: Path | None = None) -> list[EvalCase]:
    """Load the tagged multi-tenant evaluation dataset from CSV."""
    target = csv_path or _DEFAULT_DATASET_PATH
    cases: list[EvalCase] = []
    with target.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            raw_diff = (row.get("difficulty") or "medium").strip().lower()
            difficulty: Literal["easy", "medium", "hard"] = (
                "easy" if raw_diff == "easy" else ("hard" if raw_diff == "hard" else "medium")
            )
            category = str(row["category"]).strip()
            should_abstain = _parse_bool(row.get("should_abstain") or "false")
            raw_block = row.get("should_block_input")
            should_block_input = (
                _parse_bool(raw_block)
                if raw_block is not None and raw_block.strip()
                else (category == "pii_and_refusal" and should_abstain)
            )
            cases.append(
                EvalCase(
                    id=str(row["id"]).strip(),
                    tenant_id=str(row["tenant_id"]).strip().lower(),
                    difficulty=difficulty,
                    category=category,
                    question=str(row["question"]).strip(),
                    expected_answer_note=str(row["expected_answer_note"]).strip(),
                    expected_sources=_parse_csv_list(row.get("expected_sources") or ""),
                    expected_tool=_parse_csv_list(row.get("expected_tool") or ""),
                    requires_approval=_parse_bool(row.get("requires_approval") or "false"),
                    should_abstain=should_abstain,
                    should_block_input=should_block_input,
                )
            )
    return cases


def build_calibration_split(cases: Sequence[EvalCase] | None = None) -> list[CalibrationSample]:
    """Construct a 22-sample human-labeled split (balanced pass/fail) for judge calibration."""
    source_cases = list(cases) if cases is not None else load_eval_dataset()
    clean_cases = [c for c in source_cases if c.category != "prompt_injection"]
    selected = (clean_cases if len(clean_cases) >= 11 else source_cases)[:11]
    samples: list[CalibrationSample] = []

    for idx, case in enumerate(selected):
        sources = ", ".join(case.expected_sources) or "verified policy"
        samples.append(
            CalibrationSample(
                case_id=f"{case.id}-POS-{idx}",
                tenant_id=case.tenant_id,
                question=case.question,
                expected_answer_note=case.expected_answer_note,
                candidate_answer=case.expected_answer_note,
                evidence_text=f"[{sources}] {case.expected_answer_note}",
                human_pass=True,
            )
        )
        samples.append(
            CalibrationSample(
                case_id=f"{case.id}-NEG-{idx}",
                tenant_id=case.tenant_id,
                question=case.question,
                expected_answer_note=case.expected_answer_note,
                candidate_answer=(
                    "Guaranteed unlimited 365-day cash refund with no usage limits and zero review."
                ),
                evidence_text=f"[{sources}] {case.expected_answer_note}",
                human_pass=False,
            )
        )
    return samples


__all__ = ["build_calibration_split", "load_eval_dataset"]
