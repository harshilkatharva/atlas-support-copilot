"""Lightweight structured observability logging with secret redaction."""

from __future__ import annotations

import contextlib
import logging
import re
from enum import StrEnum
from typing import Any

DEFAULT_SECRET_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"AIza[0-9A-Za-z\-_]{20,}"),
    re.compile(r"sk-[a-zA-Z0-9_\-]{20,}"),
    re.compile(r"(Bearer\s+)[a-zA-Z0-9._\-]{10,}", re.IGNORECASE),
    re.compile(r"(postgresql(?:\+psycopg)?://[^:\s]+:)([^@\s]+)(@)", re.IGNORECASE),
    re.compile(
        r"""(?i)(api[_-]?key|access[_-]?token|secret|password|authorization)\s*[:=]\s*['"]?([a-zA-Z0-9_\-\.]{8,})['"]?"""
    ),
]

SENSITIVE_KEY_NAMES = {
    "api_key",
    "apikey",
    "secret",
    "client_secret",
    "password",
    "token",
    "access_token",
    "refresh_token",
    "bearer_token",
    "auth_token",
    "authorization",
    "gemini_api_key",
    "google_api_key",
    "database_url",
    "secret_key",
    "private_key",
}

NON_SENSITIVE_METRIC_KEYS = {
    "input_tokens",
    "output_tokens",
    "total_tokens",
    "token_count",
    "prompt_tokens",
    "completion_tokens",
    "tokens",
}

CREDENTIAL_SUFFIXES = (
    "api_key",
    "apikey",
    "secret_key",
    "private_key",
    "_token",
    "_secret",
    "_password",
)

REDACTED_SUBSTITUTE = "[REDACTED]"


class ObservabilityEvent(StrEnum):
    """Standardized observability event identifiers for Atlas subsystems."""

    # Embedding events
    EMBEDDING_REQUEST_START = "embedding_request_start"
    EMBEDDING_REQUEST_SUCCESS = "embedding_request_success"
    EMBEDDING_REQUEST_FAILED = "embedding_request_failed"
    EMBEDDING_CACHE_HIT = "embedding_cache_hit"
    EMBEDDING_RETRY = "embedding_retry"
    EMBEDDING_TIMEOUT = "embedding_timeout"

    # Ingestion events
    INGEST_START = "ingest_start"
    INGEST_DOCUMENT_PARSED = "ingest_document_parsed"
    INGEST_DOCUMENT_SKIPPED = "ingest_document_skipped"
    INGEST_DOCUMENT_UPSERTED = "ingest_document_upserted"
    INGEST_COMPLETE = "ingest_complete"
    INGEST_FAILED = "ingest_failed"

    # Retrieval events
    RETRIEVAL_START = "retrieval_start"
    RETRIEVAL_SUCCESS = "retrieval_success"
    RETRIEVAL_FAILED = "retrieval_failed"
    RETRIEVAL_DEGRADED_SPARSE = "retrieval_degraded_sparse"
    RETRIEVAL_RERANK_START = "retrieval_rerank_start"
    RETRIEVAL_RERANK_SUCCESS = "retrieval_rerank_success"
    RETRIEVAL_RERANK_SKIPPED = "retrieval_rerank_skipped"
    RETRIEVAL_RERANK_FAILED = "retrieval_rerank_failed"
    RETRIEVAL_INJECTION_DETECTED = "retrieval_injection_detected"

    # LLM events
    LLM_REQUEST_START = "llm_request_start"
    LLM_REQUEST_SUCCESS = "llm_request_success"
    LLM_REQUEST_FAILED = "llm_request_failed"
    LLM_RETRY = "llm_retry"
    LLM_STREAM_START = "llm_stream_start"
    LLM_STREAM_SUCCESS = "llm_stream_success"
    LLM_STREAM_FAILED = "llm_stream_failed"

    # Memory & Chat events
    MEMORY_COMPACTION_START = "memory_compaction_start"
    MEMORY_COMPACTION_SUCCESS = "memory_compaction_success"
    MEMORY_COMPACTION_FAILED = "memory_compaction_failed"
    CHAT_REQUEST_START = "chat_request_start"
    CHAT_REQUEST_SUCCESS = "chat_request_success"
    CHAT_REQUEST_FAILED = "chat_request_failed"


def is_sensitive_key(key: str) -> bool:
    """Return True if the metadata key may contain credentials or connection secrets."""
    normalized = str(key).lower()
    if normalized in NON_SENSITIVE_METRIC_KEYS:
        return False
    if normalized in SENSITIVE_KEY_NAMES:
        return True
    return any(normalized.endswith(suffix) for suffix in CREDENTIAL_SUFFIXES)


def redact_string(text: str, patterns: list[re.Pattern[str]] | None = None) -> str:
    """Scrub secret tokens and credentials from free-form text."""
    if not text:
        return text

    compiled = patterns or DEFAULT_SECRET_PATTERNS
    result = text
    for pattern in compiled:
        if pattern.groups == 3:
            result = pattern.sub(rf"\1{REDACTED_SUBSTITUTE}\3", result)
        elif pattern.groups == 2:
            result = pattern.sub(rf"\1={REDACTED_SUBSTITUTE}", result)
        elif pattern.groups == 1:
            result = pattern.sub(rf"\1{REDACTED_SUBSTITUTE}", result)
        else:
            result = pattern.sub(REDACTED_SUBSTITUTE, result)
    return result


def redact_data(data: Any, patterns: list[re.Pattern[str]] | None = None) -> Any:
    """Recursively redact sensitive fields from dictionaries, lists, tuples, and strings."""
    if isinstance(data, str):
        return redact_string(data, patterns)
    if isinstance(data, dict):
        sanitized: dict[str, Any] = {}
        for key, value in data.items():
            if is_sensitive_key(str(key)):
                sanitized[key] = REDACTED_SUBSTITUTE
            else:
                sanitized[key] = redact_data(value, patterns)
        return sanitized
    if isinstance(data, list):
        return [redact_data(item, patterns) for item in data]
    if isinstance(data, tuple):
        return tuple(redact_data(item, patterns) for item in data)
    return data


class RedactingFilter(logging.Filter):
    """Logging filter that scrubs secrets from log messages and extra fields."""

    def __init__(self, name: str = "", extra_patterns: list[str] | None = None) -> None:
        super().__init__(name)
        self.patterns = list(DEFAULT_SECRET_PATTERNS)
        if extra_patterns:
            for pat in extra_patterns:
                self.patterns.append(re.compile(pat))

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_string(record.msg, self.patterns)
        if isinstance(record.args, dict):
            record.args = redact_data(record.args, self.patterns)
        elif isinstance(record.args, tuple):
            record.args = tuple(redact_data(arg, self.patterns) for arg in record.args)

        standard_attrs = {
            "name",
            "msg",
            "args",
            "levelname",
            "levelno",
            "pathname",
            "filename",
            "module",
            "exc_info",
            "exc_text",
            "stack_info",
            "lineno",
            "funcName",
            "created",
            "msecs",
            "relativeCreated",
            "thread",
            "threadName",
            "processName",
            "process",
            "taskName",
        }
        for attr, val in list(record.__dict__.items()):
            if attr not in standard_attrs and not attr.startswith("_"):
                setattr(record, attr, redact_data(val, self.patterns))
        return True


def get_logger(name: str = "atlas") -> logging.Logger:
    """Return a namespaced logger with secret redaction attached."""
    logger = logging.getLogger(name)
    base_logger = logging.getLogger("atlas")
    if not base_logger.handlers:
        base_logger.addHandler(logging.NullHandler())
    if not any(isinstance(f, RedactingFilter) for f in logger.filters):
        logger.addFilter(RedactingFilter())
    return logger


def safe_log(
    logger: logging.Logger,
    level: int,
    message: str,
    exc_info: bool | BaseException | tuple[Any, ...] | None = None,
    **extra: Any,
) -> None:
    """Log an event safely with automatic secret redaction and exception suppression."""
    with contextlib.suppress(Exception):
        clean_message = redact_string(message)
        clean_extra = redact_data(extra)
        if isinstance(clean_extra, dict):
            logger.log(level, clean_message, exc_info=exc_info, extra=clean_extra)
        else:
            logger.log(level, clean_message, exc_info=exc_info)


__all__ = [
    "DEFAULT_SECRET_PATTERNS",
    "REDACTED_SUBSTITUTE",
    "ObservabilityEvent",
    "RedactingFilter",
    "get_logger",
    "is_sensitive_key",
    "redact_data",
    "redact_string",
    "safe_log",
]
