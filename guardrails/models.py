"""Pydantic models for input and output safety guardrails."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class InputGuardrailResult(BaseModel):
    """Structured outcome returned by `InputGuardrail.check`."""

    allowed: bool
    reason: str = ""
    category: Literal[
        "ok",
        "jailbreak",
        "prompt_extraction",
        "tenant_bypass",
        "length_exceeded",
    ] = "ok"
    matched_patterns: list[str] = Field(default_factory=list)
    sanitized_text: str = ""


class OutputGuardrailResult(BaseModel):
    """Structured outcome returned by `OutputGuardrail.check_and_redact`."""

    allowed: bool = True
    redacted: bool = False
    redacted_text: str
    findings: list[str] = Field(default_factory=list)


__all__ = [
    "InputGuardrailResult",
    "OutputGuardrailResult",
]
