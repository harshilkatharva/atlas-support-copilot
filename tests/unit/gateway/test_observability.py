"""Blind specification tests for gateway.observability (HealthCheckAccessFilter & install_health_log_filter)."""

from __future__ import annotations

import io
import json
import logging
from pathlib import Path
from typing import Any

import pytest

from core.config import get_settings, reset_settings
from gateway.observability import (
    HealthCheckAccessFilter,
    JsonLogFormatter,
    ObservabilityEvent,
    configure_logging,
    install_health_log_filter,
)
from ingest import cli as ingest_cli
from ingest.models import IngestResult
from ingest.pipeline import IngestionPipeline
from retrieval.pgvector_store import PGVectorStoreAdapter


def _make_access_record(
    method: str,
    path: str,
    status_code: int,
    *,
    as_uvicorn_tuple: bool,
) -> logging.LogRecord:
    if as_uvicorn_tuple:
        return logging.LogRecord(
            name="uvicorn.access",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg='%s - "%s %s HTTP/%s" %d',
            args=("127.0.0.1:1234", method, path, "1.1", status_code),
            exc_info=None,
        )
    return logging.LogRecord(
        name="uvicorn.access",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg=f'127.0.0.1:1234 - "{method} {path} HTTP/1.1" {status_code}',
        args=(),
        exc_info=None,
    )


@pytest.mark.parametrize("as_uvicorn_tuple", [True, False])
@pytest.mark.parametrize(
    ("method", "path", "status_code", "expected"),
    [
        ("GET", "/healthz", 200, False),
        ("GET", "/readyz", 200, False),
        ("GET", "/readyz", 503, True),
        ("GET", "/healthz", 500, True),
        ("POST", "/chat", 200, True),
    ],
)
def test_health_check_access_filter_suppresses_200_health_logs_only(
    as_uvicorn_tuple: bool,
    method: str,
    path: str,
    status_code: int,
    expected: bool,
) -> None:
    """HealthCheckAccessFilter drops 200 /healthz and /readyz logs while allowing errors and non-health routes."""
    log_filter = HealthCheckAccessFilter()
    record = _make_access_record(
        method,
        path,
        status_code,
        as_uvicorn_tuple=as_uvicorn_tuple,
    )
    assert log_filter.filter(record) is expected


class _CapturingHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


def test_install_health_log_filter_is_idempotent_and_filters_uvicorn_access() -> None:
    """install_health_log_filter attaches HealthCheckAccessFilter once and filters uvicorn.access records."""
    logger = logging.getLogger("uvicorn.access")
    original_filters = list(logger.filters)
    original_handlers = list(logger.handlers)
    original_level = logger.level
    original_propagate = logger.propagate
    handler = _CapturingHandler()

    try:
        logger.filters.clear()
        logger.handlers.clear()
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False

        install_health_log_filter()
        install_health_log_filter()

        installed: list[Any] = [
            flt for flt in logger.filters if isinstance(flt, HealthCheckAccessFilter)
        ]
        assert len(installed) == 1

        logger.handle(_make_access_record("GET", "/healthz", 200, as_uvicorn_tuple=True))
        logger.handle(_make_access_record("GET", "/readyz", 200, as_uvicorn_tuple=False))
        logger.handle(_make_access_record("GET", "/readyz", 503, as_uvicorn_tuple=True))
        logger.handle(_make_access_record("POST", "/chat", 200, as_uvicorn_tuple=True))

        assert len(handler.records) == 2
        logged_messages = [rec.getMessage() for rec in handler.records]
        assert any("/readyz" in msg and "503" in msg for msg in logged_messages)
        assert any("/chat" in msg and "200" in msg for msg in logged_messages)
    finally:
        logger.filters[:] = original_filters
        logger.handlers[:] = original_handlers
        logger.setLevel(original_level)
        logger.propagate = original_propagate


def test_configure_logging_emits_redacted_json_and_is_idempotent(tmp_path: Path) -> None:
    """configure_logging writes single-line redacted JSON to stream/file and replaces managed handlers idempotently."""
    assert get_settings().log_level == "INFO"
    assert JsonLogFormatter is not None

    atlas_logger = logging.getLogger("atlas")
    original_handlers = list(atlas_logger.handlers)
    original_filters = list(atlas_logger.filters)
    original_level = atlas_logger.level
    original_propagate = atlas_logger.propagate

    stream_one = io.StringIO()
    stream_two = io.StringIO()
    log_file = tmp_path / "logs" / "atlas.jsonl"

    try:
        configure_logging(level="INFO", stream=stream_one, json_format=True)
        configure_logging(
            level="DEBUG",
            log_file=log_file,
            json_format=True,
            stream=stream_two,
        )

        child_logger = logging.getLogger("atlas.test.observability")
        child_logger.info(
            "Calling Gemini with AIzaSySecretTokenValue123456 and api_key=sk-secret-abc",
            extra={
                "event": "llm_request",
                "request_id": "req-obs-1",
                "tenant_id": "acme",
                "api_key": "AIzaSyExtraSecretValue987654",
            },
        )
        for handler in atlas_logger.handlers:
            handler.flush()

        # Idempotent reconfiguration replaced stream_one handler with stream_two + log_file.
        assert stream_one.getvalue() == ""

        stream_lines = [line for line in stream_two.getvalue().splitlines() if line.strip()]
        assert len(stream_lines) == 1
        record = json.loads(stream_lines[0])

        assert record["timestamp"]
        assert record["level"] == "INFO"
        assert record["logger"] == "atlas.test.observability"
        assert record["event"] == "llm_request"
        assert record["request_id"] == "req-obs-1"
        assert record["tenant_id"] == "acme"
        assert "[REDACTED]" in record["message"]
        assert "AIzaSySecretTokenValue123456" not in stream_lines[0]
        assert "sk-secret-abc" not in stream_lines[0]
        assert "AIzaSyExtraSecretValue987654" not in stream_lines[0]

        file_lines = [
            line for line in log_file.read_text(encoding="utf-8").splitlines() if line.strip()
        ]
        assert len(file_lines) == 1
        file_record = json.loads(file_lines[0])
        assert file_record["request_id"] == "req-obs-1"
        assert "AIzaSySecretTokenValue123456" not in file_lines[0]
    finally:
        for handler in list(atlas_logger.handlers):
            if handler not in original_handlers:
                atlas_logger.removeHandler(handler)
                handler.close()
        atlas_logger.handlers[:] = original_handlers
        atlas_logger.filters[:] = original_filters
        atlas_logger.setLevel(original_level)
        atlas_logger.propagate = original_propagate


def test_ingest_cli_accepts_log_level_and_log_file_flags(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """ingest.cli.main accepts --log-level and --log-file and writes structured logs."""
    atlas_logger = logging.getLogger("atlas")
    original_handlers = list(atlas_logger.handlers)
    original_filters = list(atlas_logger.filters)
    original_level = atlas_logger.level
    original_propagate = atlas_logger.propagate

    log_path = tmp_path / "ingest.log"

    async def _noop_init(self: PGVectorStoreAdapter) -> None:
        del self

    async def _fake_ingest(
        self: IngestionPipeline,
        kb_dir: Any,
        *,
        tenant_id: str = "all",
        force_reindex: bool = False,
    ) -> IngestResult:
        del self, kb_dir, tenant_id, force_reindex
        logging.getLogger("atlas.ingest.cli_test").debug(
            "Simulated ingest complete",
            extra={"event": "ingest_done", "tenant_id": "acme"},
        )
        return IngestResult(documents_processed=1, chunks_created=2, skipped=0, warnings=[])

    monkeypatch.setenv("GEMINI_API_KEY", "test-key-for-cli")
    reset_settings()
    monkeypatch.setattr(PGVectorStoreAdapter, "initialize_schema", _noop_init)
    monkeypatch.setattr(IngestionPipeline, "ingest_directory", _fake_ingest)

    try:
        exit_code = ingest_cli.main(
            ["--path", "kb", "--log-level", "DEBUG", "--log-file", str(log_path)]
        )
        assert exit_code == 0
        assert log_path.is_file()
        log_lines = [
            line for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()
        ]
        assert any(json.loads(line).get("event") == "ingest_done" for line in log_lines)
    finally:
        reset_settings()
        for handler in list(atlas_logger.handlers):
            if handler not in original_handlers:
                atlas_logger.removeHandler(handler)
                handler.close()
        atlas_logger.handlers[:] = original_handlers
        atlas_logger.filters[:] = original_filters
        atlas_logger.setLevel(original_level)
        atlas_logger.propagate = original_propagate


def test_observability_event_exposes_timeout_events() -> None:
    """ObservabilityEvent defines agent_timeout, mcp_tool_timeout, and llm_timeout."""
    assert ObservabilityEvent.AGENT_TIMEOUT.value == "agent_timeout"
    assert ObservabilityEvent.MCP_TOOL_TIMEOUT.value == "mcp_tool_timeout"
    assert ObservabilityEvent.LLM_TIMEOUT.value == "llm_timeout"
