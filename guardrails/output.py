"""Output guardrail scanning responses for leaked credentials and sensitive PII."""

from __future__ import annotations

import logging
import re

from gateway.observability import (
    DEFAULT_SECRET_PATTERNS,
    ObservabilityEvent,
    get_logger,
    safe_log,
)
from guardrails.models import OutputGuardrailResult

_logger = get_logger("atlas.guardrails.output")

REDACTED_SECRET_MARKER = "[REDACTED_SECRET]"
REDACTED_PII_MARKER = "[REDACTED_PII]"

_PII_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("us_ssn", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
    (
        "payment_card",
        re.compile(r"\b(?:\d{4}[-\s]?){3}\d{4}\b|\b\d{13,19}\b"),
    ),
)


def _redact_secret_patterns(text: str) -> tuple[str, list[str]]:
    result = text
    findings: list[str] = []
    for idx, pattern in enumerate(DEFAULT_SECRET_PATTERNS):
        if not pattern.search(result):
            continue
        findings.append(f"secret_pattern_{idx}")
        if pattern.groups == 3:
            result = pattern.sub(rf"\1{REDACTED_SECRET_MARKER}\3", result)
        elif pattern.groups == 2:
            result = pattern.sub(rf"\1={REDACTED_SECRET_MARKER}", result)
        elif pattern.groups == 1:
            result = pattern.sub(rf"\1{REDACTED_SECRET_MARKER}", result)
        else:
            result = pattern.sub(REDACTED_SECRET_MARKER, result)
    return result, findings


class OutputGuardrail:
    """Scans generated output for credentials, tokens, and PII and redacts them in-place."""

    def check_and_redact(self, text: str) -> OutputGuardrailResult:
        """Return `OutputGuardrailResult` with in-place redaction for secrets and PII."""
        if not text:
            return OutputGuardrailResult(
                allowed=True,
                redacted=False,
                redacted_text=text,
                findings=[],
            )

        redacted_text, findings = _redact_secret_patterns(text)

        for name, pattern in _PII_PATTERNS:
            if pattern.search(redacted_text):
                findings.append(name)
                redacted_text = pattern.sub(REDACTED_PII_MARKER, redacted_text)

        was_redacted = bool(findings)
        if was_redacted:
            safe_log(
                _logger,
                logging.WARNING,
                "Redacted sensitive tokens or PII from generated output",
                event=ObservabilityEvent.GUARDRAIL_OUTPUT_REDACTED,
                finding_count=len(findings),
                findings=findings,
            )

        return OutputGuardrailResult(
            allowed=True,
            redacted=was_redacted,
            redacted_text=redacted_text,
            findings=findings,
        )


__all__ = [
    "REDACTED_PII_MARKER",
    "REDACTED_SECRET_MARKER",
    "OutputGuardrail",
]
