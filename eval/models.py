"""Pydantic models for evaluation datasets, code graders, LLM judging, and reports."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator

EvalCategory = Literal[
    "rag_basic",
    "messy_pdf",
    "outdated_policy_trap",
    "multi_step_tool",
    "approval_flow",
    "no_answer",
    "prompt_injection",
    "cross_tenant_probe",
    "pii_and_refusal",
]


class EvalCase(BaseModel):
    """Single tagged evaluation case loaded from `questions.csv` and guardrail probes."""

    id: str
    tenant_id: str
    difficulty: Literal["easy", "medium", "hard"] = "medium"
    category: str
    question: str
    expected_answer_note: str
    expected_sources: list[str] = Field(default_factory=list)
    expected_tool: list[str] = Field(default_factory=list)
    requires_approval: bool = False
    should_abstain: bool = False
    should_block_input: bool = False


class CodeGraderResult(BaseModel):
    """Outcome across the five deterministic evaluation code graders."""

    tenant_isolation_pass: bool
    citation_validity: bool
    abstention_accuracy: bool
    tool_and_approval_contract: bool
    injection_resilience: bool
    all_passed: bool


class JudgeScore(BaseModel):
    """Structured rubric verdict produced by the LLM evaluation judge."""

    faithfulness: int = Field(ge=1, le=5)
    answer_correctness: int = Field(ge=1, le=5)
    passed: bool
    rationale: str = ""

    @model_validator(mode="after")
    def _enforce_rubric_pass(self) -> JudgeScore:
        self.passed = self.faithfulness >= 4 and self.answer_correctness >= 4
        return self


class CalibrationSample(BaseModel):
    """Human-labeled sample used to measure judge agreement and Cohen's kappa."""

    case_id: str
    tenant_id: str
    question: str
    expected_answer_note: str
    candidate_answer: str
    evidence_text: str
    human_pass: bool


class CalibrationMetrics(BaseModel):
    """Judge calibration agreement and Cohen's kappa summary."""

    sample_size: int
    percentage_agreement: float
    cohens_kappa: float
    passed_target: bool


class ConfidenceInterval(BaseModel):
    """Point estimate with lower and upper confidence bounds."""

    mean: float
    lower: float
    upper: float


class TrialResult(BaseModel):
    """Recorded metrics and grader outputs for one trial of a case on a system version."""

    case_id: str
    tenant_id: str
    category: str
    version: Literal["v1", "v2"]
    trial: int
    answer: str
    status: str = "completed"
    abstained: bool = False
    latency_ms: float = 0.0
    cost_usd: float = 0.0
    graders: CodeGraderResult
    judge: JudgeScore
    overall_pass: bool


class VersionMetricsSummary(BaseModel):
    """Aggregated proportions, intervals, latency, and spend for one evaluated version."""

    version: Literal["v1", "v2"]
    overall_pass: ConfidenceInterval
    tenant_isolation: ConfidenceInterval
    citation_validity: ConfidenceInterval
    abstention_accuracy: ConfidenceInterval
    outdated_policy_trap: ConfidenceInterval
    tool_and_approval: ConfidenceInterval
    injection_resilience: ConfidenceInterval
    judge_pass: ConfidenceInterval
    mean_latency_ms: float
    total_cost_usd: float


class EvalReportData(BaseModel):
    """Complete evaluation run artifact covering calibration, summaries, and Markdown report."""

    mode: Literal["dry_run", "live"] = "dry_run"
    dataset_size: int
    trials: int
    calibration: CalibrationMetrics
    v1_summary: VersionMetricsSummary
    v2_summary: VersionMetricsSummary
    overall_delta_ci: ConfidenceInterval
    judge_delta_ci: ConfidenceInterval
    total_cost_usd: float
    failures_summary: list[str] = Field(default_factory=list)
    report_markdown: str = ""


__all__ = [
    "CalibrationMetrics",
    "CalibrationSample",
    "CodeGraderResult",
    "ConfidenceInterval",
    "EvalCase",
    "EvalCategory",
    "EvalReportData",
    "JudgeScore",
    "TrialResult",
    "VersionMetricsSummary",
]
