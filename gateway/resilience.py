"""Async retry policy with exponential backoff, full jitter, and Retry-After support."""

from __future__ import annotations

import asyncio
import random
import re
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any

from .exceptions import (
    EmbeddingDimensionError,
    IncompatibleEmbeddingError,
    IngestionError,
    LLMValidationError,
    MemoryValidationError,
    TenantIsolationError,
    ToolValidationError,
)

PERMANENT_ERROR_CODES = {
    "invalid_api_key",
    "authentication_error",
    "permission_denied",
    "insufficient_quota",
    "billing_not_active",
    "account_deactivated",
    "invalid_request_error",
}


@dataclass
class RetryPolicy:
    """Configurable asynchronous retry and timeout policy."""

    max_retries: int = 3
    initial_backoff: float = 0.5
    max_backoff: float = 10.0
    backoff_multiplier: float = 2.0
    jitter: bool = True
    timeout_seconds: float = 30.0


_RETRY_AFTER_RE = re.compile(r"retry[-_\s]+after\s*[:=]?\s*([0-9]+(?:\.[0-9]+)?)\s*s?", re.I)
_GEMINI_RETRY_RE = re.compile(
    r"(?:retry\s+in|retrydelay['\"]?\s*[:=])\s*['\"]?("
    r"(?:\d+\s*h(?:\s*\d+\s*m)?(?:\s*\d+(?:\.\d+)?\s*s)?)"
    r"|(?:\d+\s*m(?:\s*\d+(?:\.\d+)?\s*s)?)"
    r"|(?:\d+(?:\.\d+)?\s*s?)"
    r")",
    re.IGNORECASE,
)


def _parse_duration_seconds(duration_str: str) -> float | None:
    clean = duration_str.strip().lower()
    if not clean:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", clean):
        return float(clean)

    total = 0.0
    matched = False
    for pattern, multiplier in (
        (r"(\d+)\s*h", 3600.0),
        (r"(\d+)\s*m(?!s)", 60.0),
        (r"(\d+(?:\.\d+)?)\s*s", 1.0),
    ):
        unit_match = re.search(pattern, clean)
        if unit_match:
            total += float(unit_match.group(1)) * multiplier
            matched = True
    return total if matched else None


def extract_retry_after(error: Exception) -> float | None:
    """Extract Retry-After / Gemini retryDelay duration in seconds from headers or message."""
    headers = getattr(error, "headers", None) or getattr(
        getattr(error, "response", None), "headers", None
    )
    if headers and isinstance(headers, dict):
        retry_val = headers.get("retry-after") or headers.get("Retry-After")
        if retry_val is not None:
            try:
                parsed = float(retry_val)
                if parsed >= 0:
                    return parsed
            except (ValueError, TypeError):
                pass

    msg = str(error)
    match = _RETRY_AFTER_RE.search(msg)
    if match:
        try:
            parsed = float(match.group(1))
            if parsed >= 0:
                return parsed
        except ValueError:
            pass

    gemini_match = _GEMINI_RETRY_RE.search(msg)
    if gemini_match:
        parsed_gemini = _parse_duration_seconds(gemini_match.group(1))
        if parsed_gemini is not None and parsed_gemini >= 0:
            return parsed_gemini

    return None


def is_retryable_error(error: Exception) -> bool:
    """Return True when an error is transient and safe to retry."""
    if isinstance(
        error,
        (
            ValueError,
            TypeError,
            TenantIsolationError,
            EmbeddingDimensionError,
            IncompatibleEmbeddingError,
            IngestionError,
            LLMValidationError,
            MemoryValidationError,
            ToolValidationError,
        ),
    ):
        return False

    err_str = str(error).lower()
    if "requestsperday" in err_str or "requests per day" in err_str or "perday" in err_str:
        return False

    err_str = str(error).lower()
    if "requestsperday" in err_str or "requests per day" in err_str or "perday" in err_str:
        return False

    status_code = getattr(error, "status_code", None) or getattr(
        getattr(error, "response", None), "status_code", None
    )
    if status_code is not None:
        try:
            code = int(status_code)
            if code in {400, 401, 403, 404, 409, 422}:
                return False
            if code in {408, 429, 500, 502, 503, 504}:
                err_code = getattr(error, "code", "") or ""
                return str(err_code).lower() not in PERMANENT_ERROR_CODES
        except (ValueError, TypeError):
            pass

    for perm in PERMANENT_ERROR_CODES:
        if perm in err_str:
            return False

    retryable_attr = getattr(error, "retryable", None)
    if retryable_attr is False:
        return False
    if retryable_attr is True:
        return True

    if isinstance(error, (TimeoutError, ConnectionError)):
        return True

    return any(
        keyword in err_str
        for keyword in (
            "rate limit",
            "too many requests",
            "resource exhausted",
            "429",
            "overloaded",
            "service unavailable",
            "gateway timeout",
            "connection reset",
            "connection refused",
            "temporarily unavailable",
            "timed out",
        )
    )


def _compute_backoff(policy: RetryPolicy, attempt: int, error: Exception) -> float:
    suggested_wait = extract_retry_after(error)
    if suggested_wait is not None:
        return min(suggested_wait, policy.max_backoff)

    base = min(
        policy.initial_backoff * (policy.backoff_multiplier ** (attempt - 1)),
        policy.max_backoff,
    )
    if policy.jitter:
        return random.uniform(0.0, base)
    return base


async def execute_with_retry[T](
    operation: Callable[[], Coroutine[Any, Any, T]],
    policy: RetryPolicy,
    *,
    deadline: float | None = None,
    on_retry: Callable[[int, Exception, float], None] | None = None,
    timeout_exception_class: type[Exception] = TimeoutError,
) -> T:
    """Execute an async coroutine with retries, exponential backoff, jitter, and deadline."""
    effective_deadline = (
        deadline if deadline is not None else (time.monotonic() + policy.timeout_seconds)
    )

    attempt = 0
    while True:
        remaining = effective_deadline - time.monotonic()
        if remaining <= 0:
            raise timeout_exception_class("Request deadline exceeded.")

        attempt_timeout = min(remaining, policy.timeout_seconds)
        try:
            return await asyncio.wait_for(operation(), timeout=attempt_timeout)
        except TimeoutError as err:
            if attempt >= policy.max_retries:
                raise timeout_exception_class(
                    f"Request attempt timed out after {attempt_timeout:.1f}s."
                ) from err

            attempt += 1
            backoff = _compute_backoff(policy, attempt, err)
            if time.monotonic() + backoff >= effective_deadline:
                raise timeout_exception_class(
                    "Overall deadline exceeded before retry backoff completed."
                ) from err

            if on_retry is not None:
                on_retry(attempt, err, backoff)
            if backoff > 0:
                await asyncio.sleep(backoff)
        except Exception as err:
            if not is_retryable_error(err) or attempt >= policy.max_retries:
                raise

            attempt += 1
            backoff = _compute_backoff(policy, attempt, err)
            if time.monotonic() + backoff >= effective_deadline:
                raise timeout_exception_class(
                    "Overall deadline exceeded before retry backoff completed."
                ) from err

            if on_retry is not None:
                on_retry(attempt, err, backoff)
            if backoff > 0:
                await asyncio.sleep(backoff)


__all__ = [
    "PERMANENT_ERROR_CODES",
    "RetryPolicy",
    "execute_with_retry",
    "extract_retry_after",
    "is_retryable_error",
]
