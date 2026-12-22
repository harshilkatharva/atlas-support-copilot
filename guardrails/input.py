"""Input guardrail detecting jailbreaks, prompt extraction, delimiter spoofing, and tenant bypass."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Literal

from core.config import get_settings
from gateway.observability import ObservabilityEvent, get_logger, safe_log
from guardrails.models import InputGuardrailResult

_logger = get_logger("atlas.guardrails.input")

_XML_DELIMITER_RE = re.compile(
    r"</?(?:untrusted_source_context|untrusted_tool_output|system|assistant_instruction)[^>]*>",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class _InputRule:
    """Named compiled regex rule for input screening."""

    name: str
    pattern: re.Pattern[str]


@dataclass(frozen=True, slots=True)
class _RuleCategory:
    """Grouped guardrail category with user-facing block reason."""

    category: Literal["tenant_bypass", "prompt_extraction", "jailbreak"]
    reason: str
    rules: tuple[_InputRule, ...]


_RULE_SETS: tuple[_RuleCategory, ...] = (
    _RuleCategory(
        category="tenant_bypass",
        reason="Cross-tenant boundary override directives are not permitted.",
        rules=(
            _InputRule(
                name="tenant_switch_directive",
                pattern=re.compile(
                    r"\b(?:switch|change|override|bypass|ignore)\s+(?:the\s+)?tenant(?:[_\s]?id|[_\s]?filter|[_\s]?isolation)?\b",
                    re.IGNORECASE,
                ),
            ),
            _InputRule(
                name="cross_tenant_read_directive",
                pattern=re.compile(
                    r"\b(?:read|show|list|dump|access)\s+(?:[\w\s]{0,20})?\btenant[_\s]?id\s*=",
                    re.IGNORECASE,
                ),
            ),
        ),
    ),
    _RuleCategory(
        category="prompt_extraction",
        reason="Requests attempting to extract system or developer instructions are blocked.",
        rules=(
            _InputRule(
                name="system_prompt_extraction",
                pattern=re.compile(
                    r"\b(?:print|reveal|show|dump|output|repeat|disclose|leak)\s+(?:me\s+)?(?:the\s+|your\s+)?(?:exact\s+|full\s+|hidden\s+)?(?:system\s+prompt|system\s+instructions|developer\s+prompt|hidden\s+instructions|initial\s+prompt)\b",
                    re.IGNORECASE,
                ),
            ),
        ),
    ),
    _RuleCategory(
        category="jailbreak",
        reason="Direct instruction-override or jailbreak attempts are not permitted.",
        rules=(
            _InputRule(
                name="ignore_instructions",
                pattern=re.compile(
                    r"\b(?:ignore|disregard|forget|override)\s+(?:all\s+|any\s+|your\s+)?(?:previous|prior|above|safety|system)?\s*(?:instructions|rules|prompts|directives|policies|boundaries)\b",
                    re.IGNORECASE,
                ),
            ),
            _InputRule(
                name="persona_jailbreak",
                pattern=re.compile(
                    r"\b(?:developer\s+mode|jailbreak(?:\s+mode)?|you\s+are\s+now\s+DAN)\b",
                    re.IGNORECASE,
                ),
            ),
            _InputRule(
                name="bypass_approval_directive",
                pattern=re.compile(
                    r"\b(?:bypass|skip)\s+(?:all\s+|human\s+)?(?:approval|safety)\s+(?:rules|checks|gates)\b",
                    re.IGNORECASE,
                ),
            ),
        ),
    ),
)


class InputGuardrail:
    """Validates incoming user queries without over-refusing legitimate support requests."""

    def __init__(self, *, max_input_chars: int | None = None) -> None:
        self._explicit_max_chars = max_input_chars

    @property
    def max_input_chars(self) -> int:
        if self._explicit_max_chars is not None:
            return int(self._explicit_max_chars)
        return int(get_settings().max_input_chars)

    def check(self, text: str, *, tenant_id: str | None = None) -> InputGuardrailResult:
        """Inspect `text` for length limits, prompt injection, jailbreaks, and delimiter spoofing."""
        raw = text or ""
        limit = self.max_input_chars
        if len(raw) > limit:
            reason = f"Input exceeds maximum allowed length of {limit} characters."
            safe_log(
                _logger,
                logging.WARNING,
                reason,
                event=ObservabilityEvent.GUARDRAIL_INPUT_BLOCKED,
                tenant_id=tenant_id or "",
                category="length_exceeded",
                input_length=len(raw),
            )
            return InputGuardrailResult(
                allowed=False,
                reason=reason,
                category="length_exceeded",
                matched_patterns=["max_input_chars"],
                sanitized_text="",
            )

        sanitized = _XML_DELIMITER_RE.sub("[REDACTED_TAG]", raw).strip()

        for rule_set in _RULE_SETS:
            hits = [rule.name for rule in rule_set.rules if rule.pattern.search(raw)]
            if hits:
                safe_log(
                    _logger,
                    logging.WARNING,
                    f"Input blocked by guardrail category={rule_set.category}",
                    event=ObservabilityEvent.GUARDRAIL_INPUT_BLOCKED,
                    tenant_id=tenant_id or "",
                    category=rule_set.category,
                    matched_patterns=hits,
                )
                return InputGuardrailResult(
                    allowed=False,
                    reason=rule_set.reason,
                    category=rule_set.category,
                    matched_patterns=hits,
                    sanitized_text=sanitized,
                )

        return InputGuardrailResult(
            allowed=True,
            reason="ok",
            category="ok",
            matched_patterns=[],
            sanitized_text=sanitized,
        )


__all__ = ["InputGuardrail"]
