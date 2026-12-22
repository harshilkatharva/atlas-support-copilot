"""Evaluation dataset, statistical helpers, code graders, judge, and runner."""

from eval.dataset import build_calibration_split, load_eval_dataset
from eval.graders import grade_case
from eval.judge import LLMJudge
from eval.models import (
    CalibrationMetrics,
    CalibrationSample,
    CodeGraderResult,
    ConfidenceInterval,
    EvalCase,
    EvalReportData,
    JudgeScore,
    TrialResult,
    VersionMetricsSummary,
)
from eval.runner import run_evaluation
from eval.stats import compute_cohens_kappa, paired_bootstrap_delta, wilson_interval

__all__ = [
    "CalibrationMetrics",
    "CalibrationSample",
    "CodeGraderResult",
    "ConfidenceInterval",
    "EvalCase",
    "EvalReportData",
    "JudgeScore",
    "LLMJudge",
    "TrialResult",
    "VersionMetricsSummary",
    "build_calibration_split",
    "compute_cohens_kappa",
    "grade_case",
    "load_eval_dataset",
    "paired_bootstrap_delta",
    "run_evaluation",
    "wilson_interval",
]
