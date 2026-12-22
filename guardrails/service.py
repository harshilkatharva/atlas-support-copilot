"""Unified guardrail facade combining input safety checks and output redaction."""

from __future__ import annotations

from guardrails.input import InputGuardrail
from guardrails.models import InputGuardrailResult, OutputGuardrailResult
from guardrails.output import OutputGuardrail


class GuardrailService:
    """Coordinates pre-execution input screening and pre-delivery output redaction."""

    def __init__(
        self,
        *,
        input_guardrail: InputGuardrail | None = None,
        output_guardrail: OutputGuardrail | None = None,
    ) -> None:
        self.input_guardrail = input_guardrail or InputGuardrail()
        self.output_guardrail = output_guardrail or OutputGuardrail()

    def inspect_input(self, query: str, *, tenant_id: str | None = None) -> InputGuardrailResult:
        """Validate and sanitize an incoming customer query."""
        return self.input_guardrail.check(query, tenant_id=tenant_id)

    def inspect_output(self, text: str) -> OutputGuardrailResult:
        """Scan and redact secrets or sensitive PII from generated text."""
        return self.output_guardrail.check_and_redact(text)


__all__ = ["GuardrailService"]
