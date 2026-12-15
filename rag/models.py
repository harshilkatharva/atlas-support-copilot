"""Structured output schema for grounded RAG answers and selective turn pinning."""

from __future__ import annotations

from pydantic import BaseModel, Field


class GroundedAnswerOutput(BaseModel):
    """Structured LLM output for grounded RAG answers, citations, and memory pinning."""

    answer: str
    sufficient_context: bool = True
    cited_chunk_ids: list[str] = Field(default_factory=list)
    pin_user_message: bool = False
    pin_reason: str = ""


__all__ = ["GroundedAnswerOutput"]
