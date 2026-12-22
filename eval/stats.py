"""Statistical confidence intervals (Wilson score, paired bootstrap) and Cohen's kappa."""

from __future__ import annotations

import math
from collections.abc import Sequence
from statistics import NormalDist

import numpy as np

from eval.models import CalibrationMetrics, ConfidenceInterval


def wilson_interval(
    successes: int,
    total: int,
    *,
    confidence: float = 0.95,
) -> ConfidenceInterval:
    """Compute bounded Wilson score confidence interval for a binomial proportion."""
    if total <= 0:
        return ConfidenceInterval(mean=0.0, lower=0.0, upper=0.0)

    safe_successes = max(0, min(int(successes), int(total)))
    p = safe_successes / total
    z = float(NormalDist().inv_cdf(1.0 - (1.0 - confidence) / 2.0))
    z2 = z * z
    denom = 1.0 + z2 / total
    center = (p + z2 / (2.0 * total)) / denom
    half_width = (z * math.sqrt((p * (1.0 - p) + z2 / (4.0 * total)) / total)) / denom
    lower = max(0.0, center - half_width)
    upper = min(1.0, center + half_width)
    return ConfidenceInterval(
        mean=round(p, 6),
        lower=round(lower, 6),
        upper=round(upper, 6),
    )


def paired_bootstrap_delta(
    v1_values: Sequence[float],
    v2_values: Sequence[float],
    *,
    n_resamples: int = 10_000,
    seed: int = 42,
    confidence: float = 0.95,
) -> ConfidenceInterval:
    """Compute paired bootstrap mean and CI for `(v2_values - v1_values)`."""
    if len(v1_values) != len(v2_values):
        raise ValueError("v1_values and v2_values must have equal length.")
    if not v1_values:
        return ConfidenceInterval(mean=0.0, lower=0.0, upper=0.0)

    arr1 = np.asarray(v1_values, dtype=np.float64)
    arr2 = np.asarray(v2_values, dtype=np.float64)
    diffs = arr2 - arr1
    observed_mean = float(np.mean(diffs))

    if len(diffs) == 1:
        return ConfidenceInterval(
            mean=round(observed_mean, 6),
            lower=round(observed_mean, 6),
            upper=round(observed_mean, 6),
        )

    rng = np.random.default_rng(seed)
    indices = rng.integers(0, len(diffs), size=(max(1, int(n_resamples)), len(diffs)))
    resample_means = np.mean(diffs[indices], axis=1)
    alpha = (1.0 - confidence) / 2.0
    lower = float(np.quantile(resample_means, alpha))
    upper = float(np.quantile(resample_means, 1.0 - alpha))
    return ConfidenceInterval(
        mean=round(observed_mean, 6),
        lower=round(lower, 6),
        upper=round(upper, 6),
    )


def compute_cohens_kappa(
    human_labels: Sequence[bool],
    judge_labels: Sequence[bool],
    *,
    target_kappa: float = 0.70,
) -> CalibrationMetrics:
    """Compute binary percentage agreement and Cohen's kappa between human and judge labels."""
    if len(human_labels) != len(judge_labels):
        raise ValueError("human_labels and judge_labels must have equal length.")
    total = len(human_labels)
    if total == 0:
        return CalibrationMetrics(
            sample_size=0,
            percentage_agreement=0.0,
            cohens_kappa=0.0,
            passed_target=False,
        )

    h = [bool(x) for x in human_labels]
    j = [bool(x) for x in judge_labels]
    agree = sum(1 for a, b in zip(h, j, strict=True) if a == b)
    po = agree / total

    p_human_pos = sum(1 for x in h if x) / total
    p_judge_pos = sum(1 for x in j if x) / total
    pe = (p_human_pos * p_judge_pos) + ((1.0 - p_human_pos) * (1.0 - p_judge_pos))

    kappa = (1.0 if po >= 1.0 - 1e-12 else 0.0) if abs(1.0 - pe) < 1e-12 else (po - pe) / (1.0 - pe)

    return CalibrationMetrics(
        sample_size=total,
        percentage_agreement=round(po, 6),
        cohens_kappa=round(kappa, 6),
        passed_target=kappa >= target_kappa,
    )


__all__ = [
    "compute_cohens_kappa",
    "paired_bootstrap_delta",
    "wilson_interval",
]
