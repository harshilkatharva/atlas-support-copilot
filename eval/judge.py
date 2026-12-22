"""LLM judge wrapper and calibration runner routed strictly through gateway."""

from __future__ import annotations

from collections.abc import Sequence

from core.config import get_settings
from eval.models import CalibrationMetrics, CalibrationSample, EvalCase, JudgeScore
from eval.stats import compute_cohens_kappa
from gateway.llm import ChatMessage, LLMProviderManager
from prompts.manager import PromptTemplateManager


class LLMJudge:
    """Evaluates answer faithfulness and correctness using the configured judge model."""

    def __init__(
        self,
        *,
        llm_service: LLMProviderManager | None = None,
        prompt_manager: PromptTemplateManager | None = None,
        model: str | None = None,
    ) -> None:
        self.llm_service = llm_service or LLMProviderManager()
        self.prompt_manager = prompt_manager or PromptTemplateManager()
        self.model = str(model or get_settings().judge_model)
        self.total_cost_usd: float = 0.0

    async def score(
        self,
        case: EvalCase,
        *,
        candidate_answer: str,
        evidence_text: str = "",
    ) -> JudgeScore:
        """Score a candidate answer against evidence and reference note using `JudgeScore`."""
        sys_prompt, user_prompt = self.prompt_manager.render_eval_judge_prompts(
            tenant_id=case.tenant_id,
            question=case.question,
            expected_answer_note=case.expected_answer_note,
            candidate_answer=candidate_answer,
            evidence_text=evidence_text,
        )
        response = await self.llm_service.complete(
            [
                ChatMessage(role="system", content=sys_prompt),
                ChatMessage(role="user", content=user_prompt),
            ],
            model=self.model,
            response_schema=JudgeScore,
        )
        self.total_cost_usd += float(getattr(response.usage, "cost_usd", 0.0) or 0.0)
        if isinstance(response.parsed, JudgeScore):
            return response.parsed
        return JudgeScore.model_validate_json(response.content)

    async def calibrate(
        self,
        samples: Sequence[CalibrationSample],
        *,
        target_kappa: float = 0.70,
    ) -> CalibrationMetrics:
        """Run the judge over human-labeled samples and compute agreement + Cohen's kappa."""
        human_labels: list[bool] = []
        judge_labels: list[bool] = []
        for sample in samples:
            eval_case = EvalCase(
                id=sample.case_id,
                tenant_id=sample.tenant_id,
                category="calibration",
                question=sample.question,
                expected_answer_note=sample.expected_answer_note,
            )
            verdict = await self.score(
                eval_case,
                candidate_answer=sample.candidate_answer,
                evidence_text=sample.evidence_text,
            )
            human_labels.append(sample.human_pass)
            judge_labels.append(verdict.passed)
        return compute_cohens_kappa(
            human_labels,
            judge_labels,
            target_kappa=target_kappa,
        )


__all__ = ["LLMJudge"]
