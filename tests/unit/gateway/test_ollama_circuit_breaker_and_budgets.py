"""Blind specification tests for OllamaLLMProvider, CircuitBreaker, BudgetTracker, and traces."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import BaseModel, ValidationError

from core.config import Settings, get_settings, reset_settings
from gateway.budgets import BudgetStatus, BudgetTracker
from gateway.circuit_breaker import CircuitBreaker
from gateway.exceptions import AtlasError, BudgetExceededError, LLMValidationError
from gateway.llm.manager import LLMProviderManager
from gateway.llm.models import ChatMessage, LLMResponse, LLMUsage
from gateway.llm.ollama_provider import OllamaLLMProvider
from gateway.observability import ObservabilityEvent
from gateway.resilience import RetryPolicy
from gateway.traces import (
    InMemoryTraceStore,
    PostgresTraceStore,
    RequestTraceRecord,
    TraceStoreProtocol,
    export_traces_jsonl,
)


class _StructuredReply(BaseModel):
    answer: str
    sufficient_context: bool = True


class _ControllablePrimaryProvider:
    """Fake primary LLM provider that can toggle outage state on demand."""

    def __init__(self) -> None:
        self.should_fail = True
        self.complete_calls = 0

    @property
    def provider_name(self) -> str:
        return "google"

    @property
    def default_model(self) -> str:
        return "gemini-3.5-flash-lite"

    async def complete(
        self,
        messages: list[ChatMessage],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        response_schema: type[BaseModel] | None = None,
    ) -> LLMResponse:
        del messages, temperature, max_tokens, response_schema
        self.complete_calls += 1
        if self.should_fail:
            raise AtlasError("Simulated Gemini outage", retryable=True)
        return LLMResponse(
            content="Primary Gemini recovery response.",
            model=model or self.default_model,
            provider=self.provider_name,
            usage=LLMUsage(prompt_tokens=40, completion_tokens=10, total_tokens=50, cost_usd=0.001),
            latency_ms=5.0,
        )

    async def stream(
        self,
        messages: list[ChatMessage],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> AsyncIterator[str]:
        del messages, model, temperature, max_tokens
        if self.should_fail:
            raise AtlasError("Simulated Gemini stream outage", retryable=True)
        yield "Primary stream"


class _StaticFallbackProvider:
    """Fake local Ollama provider returning deterministic zero-cost responses."""

    def __init__(self) -> None:
        self.complete_calls = 0

    @property
    def provider_name(self) -> str:
        return "ollama"

    @property
    def default_model(self) -> str:
        return "qwen2.5:3b"

    async def complete(
        self,
        messages: list[ChatMessage],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        response_schema: type[BaseModel] | None = None,
    ) -> LLMResponse:
        del messages, temperature, max_tokens, response_schema
        self.complete_calls += 1
        return LLMResponse(
            content="Local fallback response.",
            model=model or self.default_model,
            provider=self.provider_name,
            usage=LLMUsage(prompt_tokens=30, completion_tokens=12, total_tokens=42, cost_usd=0.0),
            latency_ms=3.0,
        )

    async def stream(
        self,
        messages: list[ChatMessage],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> AsyncIterator[str]:
        del messages, model, temperature, max_tokens
        yield "Fallback "
        yield "stream."


async def test_ollama_provider_complete_schema_validation_and_stream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OllamaLLMProvider calls OpenAI /chat/completions, validates schema, streams SSE, and costs $0."""
    captured_requests: list[tuple[str, dict[str, Any]]] = []
    mode_queue = ["plain", "schema_ok", "schema_bad", "http_503", "stream"]

    def _handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        captured_requests.append((request.url.path, payload))
        mode = mode_queue.pop(0)
        if mode == "plain":
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": "Refund window is 14 days."}}],
                    "usage": {"prompt_tokens": 25, "completion_tokens": 8, "total_tokens": 33},
                },
            )
        if mode == "schema_ok":
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": '{"answer": "14 days", "sufficient_context": true}'
                            }
                        }
                    ],
                    "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
                },
            )
        if mode == "schema_bad":
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": "not-json"}}]},
            )
        if mode == "http_503":
            return httpx.Response(503, json={"error": "model loading"})
        sse_body = (
            'data: {"choices": [{"delta": {"content": "Hello "}}]}\n\n'
            'data: {"choices": [{"delta": {"content": "world"}}]}\n\n'
            "data: [DONE]\n\n"
        )
        return httpx.Response(200, text=sse_body, headers={"content-type": "text/event-stream"})

    monkeypatch.setenv("FALLBACK_MODEL", "qwen2.5:3b")
    monkeypatch.setenv("FALLBACK_BASE_URL", "http://ollama.local:11434/v1")
    reset_settings()
    try:
        provider = OllamaLLMProvider(transport=httpx.MockTransport(_handler))
        assert provider.provider_name == "ollama"
        assert provider.default_model == get_settings().fallback_model == "qwen2.5:3b"

        msgs = [ChatMessage(role="user", content="What is the refund window?")]

        plain = await provider.complete(msgs, temperature=0.1, max_tokens=128)
        assert plain.provider == "ollama"
        assert plain.model == "qwen2.5:3b"
        assert plain.content == "Refund window is 14 days."
        assert plain.usage.prompt_tokens == 25
        assert plain.usage.completion_tokens == 8
        assert plain.usage.total_tokens == 33
        assert plain.usage.cost_usd == 0.0
        assert captured_requests[0][0].endswith("/chat/completions")

        structured = await provider.complete(msgs, response_schema=_StructuredReply)
        assert isinstance(structured.parsed, _StructuredReply)
        assert structured.parsed.answer == "14 days"
        assert structured.usage.cost_usd == 0.0

        with pytest.raises(LLMValidationError):
            await provider.complete(msgs, response_schema=_StructuredReply)

        with pytest.raises(AtlasError):
            await provider.complete(msgs)

        chunks: list[str] = [chunk async for chunk in provider.stream(msgs)]
        assert "".join(chunks) == "Hello world"
    finally:
        monkeypatch.delenv("FALLBACK_MODEL", raising=False)
        monkeypatch.delenv("FALLBACK_BASE_URL", raising=False)
        reset_settings()


def test_circuit_breaker_lifecycle_and_snapshot() -> None:
    """CircuitBreaker transitions closed -> open -> half_open -> closed using injected clock."""
    now = [100.0]
    cb = CircuitBreaker(
        failure_threshold=2,
        recovery_timeout_seconds=10.0,
        time_fn=lambda: now[0],
    )

    assert cb.state == "closed"
    assert cb.allow_request() is True

    cb.record_failure()
    assert cb.state == "closed"
    assert cb.allow_request() is True

    cb.record_failure()
    assert cb.state == "open"
    assert cb.allow_request() is False

    now[0] += 5.0
    assert cb.state == "open"
    assert cb.allow_request() is False

    now[0] += 6.0
    assert cb.state == "half_open"
    assert cb.allow_request() is True

    cb.record_failure()
    assert cb.state == "open"
    assert cb.allow_request() is False

    now[0] += 10.0
    assert cb.state == "half_open"
    assert cb.allow_request() is True

    cb.record_success()
    assert cb.state == "closed"
    snap = cb.snapshot()
    assert snap["state"] == "closed"


async def test_llm_manager_circuit_breaker_fallback_short_circuit_and_recovery(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """LLMProviderManager falls back to ollama, opens circuit, short-circuits, and recovers."""
    now = [500.0]
    primary = _ControllablePrimaryProvider()
    fallback = _StaticFallbackProvider()
    cb = CircuitBreaker(
        failure_threshold=2,
        recovery_timeout_seconds=15.0,
        time_fn=lambda: now[0],
    )
    manager = LLMProviderManager(
        provider=primary,
        retry_policy=RetryPolicy(max_retries=0, initial_backoff=0.0, max_backoff=0.0, jitter=False),
        circuit_breaker=cb,
        fallback_provider="ollama",
        fallback_model="qwen2.5:3b",
    )
    manager.register_provider("ollama", fallback)

    msgs = [ChatMessage(role="user", content="Check ACME refund status.")]

    with caplog.at_level(logging.INFO):
        r1 = await manager.complete(msgs)
        assert r1.provider == "ollama"
        assert r1.fallback_used is True
        assert cb.state == "closed"

        r2 = await manager.complete(msgs)
        assert r2.provider == "ollama"
        assert r2.fallback_used is True
        assert cb.state == "open"
        assert primary.complete_calls == 2

        # While open, primary must be short-circuited and not called.
        r3 = await manager.complete(msgs)
        assert r3.provider == "ollama"
        assert r3.fallback_used is True
        assert primary.complete_calls == 2

        # After recovery timeout, probe primary and close circuit on success.
        now[0] += 16.0
        primary.should_fail = False
        r4 = await manager.complete(msgs)
        assert r4.provider == "google"
        assert r4.fallback_used is False
        assert cb.state == "closed"
        assert primary.complete_calls == 3

    emitted_events = {getattr(rec, "event", None) for rec in caplog.records}
    assert (
        ObservabilityEvent.LLM_FALLBACK_USED in emitted_events
        or ObservabilityEvent.LLM_FALLBACK_USED.value in emitted_events
    )
    assert (
        ObservabilityEvent.CIRCUIT_BREAKER_OPEN in emitted_events
        or ObservabilityEvent.CIRCUIT_BREAKER_OPEN.value in emitted_events
    )


def test_budget_tracker_enforces_all_scopes_and_daily_rollover() -> None:
    """BudgetTracker enforces request, tenant_daily, global_daily, and project_cap limits."""
    today = [date(2026, 12, 19)]
    tracker = BudgetTracker(
        max_request_budget_usd=0.05,
        tenant_daily_budget_usd=0.10,
        daily_spend_cap_usd=0.15,
        project_spend_hard_cap_usd=0.22,
        date_fn=lambda: today[0],
    )

    with pytest.raises(BudgetExceededError) as req_exc:
        tracker.check_request_budget("acme", estimated_usd=0.06)
    assert req_exc.value.scope == "request"

    tracker.check_and_record("acme", 0.04)
    tracker.check_and_record("acme", 0.04)

    with pytest.raises(BudgetExceededError) as tenant_exc:
        tracker.check_and_record("acme", 0.03)
    assert tenant_exc.value.scope == "tenant_daily"

    # Other tenant remains unaffected until global daily cap is reached.
    tracker.check_and_record("globex", 0.05)

    with pytest.raises(BudgetExceededError) as global_exc:
        tracker.check_and_record("globex", 0.03)
    assert global_exc.value.scope == "global_daily"

    # Day rollover resets daily counters while preserving cumulative project spend (0.13).
    today[0] = date(2026, 12, 20)
    status = tracker.get_status("acme")
    assert isinstance(status, BudgetStatus)
    assert status.tenant_id == "acme"
    assert status.tenant_daily_usd == 0.0
    assert status.global_daily_usd == 0.0
    assert status.project_total_usd == pytest.approx(0.13)
    assert status.tenant_daily_limit_usd == pytest.approx(0.10)
    assert status.global_daily_limit_usd == pytest.approx(0.15)
    assert status.project_hard_cap_usd == pytest.approx(0.22)

    tracker.check_and_record("acme", 0.05)
    tracker.check_and_record("globex", 0.03)
    with pytest.raises(BudgetExceededError) as cap_exc:
        tracker.check_and_record("initech", 0.02)
    assert cap_exc.value.scope == "project_cap"


def test_budget_tracker_exact_cap_preflight_blocks_zero_estimate() -> None:
    """Pre-flight check_request_budget(..., estimated_usd=0.0) blocks at exact cap equality."""
    # 1. tenant_daily exact limit
    t_tenant = BudgetTracker(
        max_request_budget_usd=0.10,
        tenant_daily_budget_usd=0.05,
        daily_spend_cap_usd=0.20,
        project_spend_hard_cap_usd=0.50,
    )
    t_tenant.check_and_record("acme", 0.05)
    with pytest.raises(BudgetExceededError) as tenant_exc:
        t_tenant.check_request_budget("acme", estimated_usd=0.0)
    assert tenant_exc.value.scope == "tenant_daily"

    # 2. global_daily exact limit
    t_global = BudgetTracker(
        max_request_budget_usd=0.10,
        tenant_daily_budget_usd=0.20,
        daily_spend_cap_usd=0.10,
        project_spend_hard_cap_usd=0.50,
    )
    t_global.check_and_record("acme", 0.05)
    t_global.check_and_record("globex", 0.05)
    with pytest.raises(BudgetExceededError) as global_exc:
        t_global.check_request_budget("initech", estimated_usd=0.0)
    assert global_exc.value.scope == "global_daily"

    # 3. project_cap exact limit (even after daily counters roll over)
    today = [date(2026, 12, 19)]
    t_project = BudgetTracker(
        max_request_budget_usd=0.20,
        tenant_daily_budget_usd=0.50,
        daily_spend_cap_usd=0.50,
        project_spend_hard_cap_usd=0.10,
        date_fn=lambda: today[0],
    )
    t_project.check_and_record("acme", 0.10)
    today[0] = date(2026, 12, 20)
    with pytest.raises(BudgetExceededError) as cap_exc:
        t_project.check_request_budget("globex", estimated_usd=0.0)
    assert cap_exc.value.scope == "project_cap"


def test_budget_tracker_record_on_exceed_behavior() -> None:
    """check_and_record(..., record_on_exceed=True) records spend before raising; default leaves counters unchanged."""
    tracker = BudgetTracker(
        max_request_budget_usd=0.01,
        tenant_daily_budget_usd=0.05,
        daily_spend_cap_usd=0.10,
        project_spend_hard_cap_usd=0.20,
    )

    with pytest.raises(BudgetExceededError):
        tracker.check_and_record("acme", 0.02)

    unchanged = tracker.get_status("acme")
    assert unchanged.tenant_daily_usd == 0.0
    assert unchanged.global_daily_usd == 0.0
    assert unchanged.project_total_usd == 0.0

    with pytest.raises(BudgetExceededError) as exc:
        tracker.check_and_record("acme", 0.02, record_on_exceed=True)
    assert exc.value.scope == "request"

    recorded = tracker.get_status("acme")
    assert recorded.tenant_daily_usd == pytest.approx(0.02)
    assert recorded.global_daily_usd == pytest.approx(0.02)
    assert recorded.project_total_usd == pytest.approx(0.02)


class _InMemoryBudgetStore:
    """In-memory double of BudgetStore supporting load_totals and record_spend."""

    def __init__(self) -> None:
        self._daily: dict[date, dict[str, float]] = {}
        self._project_total: float = 0.0

    async def load_totals(self, day: date | None = None) -> tuple[dict[str, float], float, float]:
        target_day = day or date(2026, 12, 19)
        tenant_map = dict(self._daily.get(target_day, {}))
        return tenant_map, sum(tenant_map.values()), self._project_total

    async def record_spend(
        self, *args: Any, **kwargs: Any
    ) -> tuple[dict[str, float], float, float]:
        tenant_id = kwargs.get("tenant_id")
        amount_usd = kwargs.get("amount_usd")
        day = kwargs.get("day")
        for arg in args:
            if isinstance(arg, date) and day is None:
                day = arg
            elif isinstance(arg, str) and tenant_id is None:
                tenant_id = arg
            elif isinstance(arg, (int, float)) and amount_usd is None:
                amount_usd = float(arg)
        assert isinstance(tenant_id, str)
        assert isinstance(amount_usd, (int, float))
        target_day = day if isinstance(day, date) else date(2026, 12, 19)
        day_map = self._daily.setdefault(target_day, {})
        day_map[tenant_id] = day_map.get(tenant_id, 0.0) + float(amount_usd)
        self._project_total += float(amount_usd)
        return dict(day_map), sum(day_map.values()), self._project_total


async def test_budget_tracker_store_hydration_and_async_persistence() -> None:
    """check_and_record_async persists spend and sync_from_store restores daily and project totals."""
    today = [date(2026, 12, 19)]
    store: Any = _InMemoryBudgetStore()
    tracker = BudgetTracker(
        max_request_budget_usd=0.05,
        tenant_daily_budget_usd=0.10,
        daily_spend_cap_usd=0.20,
        project_spend_hard_cap_usd=0.50,
        date_fn=lambda: today[0],
        store=store,
    )

    await tracker.check_and_record_async("acme", 0.03)
    await tracker.check_and_record_async("globex", 0.02)

    fresh = BudgetTracker(
        max_request_budget_usd=0.05,
        tenant_daily_budget_usd=0.10,
        daily_spend_cap_usd=0.20,
        project_spend_hard_cap_usd=0.50,
        date_fn=lambda: today[0],
        store=store,
    )
    await fresh.sync_from_store()

    acme_status = fresh.get_status("acme")
    assert acme_status.tenant_daily_usd == pytest.approx(0.03)
    assert acme_status.global_daily_usd == pytest.approx(0.05)
    assert acme_status.project_total_usd == pytest.approx(0.05)

    globex_status = fresh.get_status("globex")
    assert globex_status.tenant_daily_usd == pytest.approx(0.02)


async def test_trace_store_tenant_isolation_and_jsonl_export(tmp_path: Path) -> None:
    """Trace stores enforce strict tenant filtering and JSONL export writes valid records."""
    store = InMemoryTraceStore()
    protocol_store: TraceStoreProtocol = store
    assert protocol_store is store
    assert hasattr(PostgresTraceStore, "record")
    assert hasattr(PostgresTraceStore, "list_traces")
    t1 = RequestTraceRecord(
        request_id="req-acme-1",
        tenant_id="acme",
        session_id="s1",
        model="gemini-3.5-flash-lite",
        prompt_tokens=100,
        completion_tokens=40,
        latency_ms=12.5,
        cost_usd=0.0002,
        fallback_used=False,
    )
    t2 = RequestTraceRecord(
        request_id="req-acme-2",
        tenant_id="acme",
        session_id="s2",
        model="qwen2.5:3b",
        prompt_tokens=80,
        completion_tokens=20,
        latency_ms=22.0,
        cost_usd=0.0,
        fallback_used=True,
    )
    t3 = RequestTraceRecord(
        request_id="req-globex-1",
        tenant_id="globex",
        session_id="s1",
        model="gemini-3.5-flash-lite",
        prompt_tokens=60,
        completion_tokens=15,
        latency_ms=9.0,
        cost_usd=0.0001,
        fallback_used=False,
    )

    await store.record(t1)
    await store.record(t2)
    await store.record(t3)

    acme_traces = await store.list_traces("acme", limit=10)
    assert len(acme_traces) == 2
    assert {tr.request_id for tr in acme_traces} == {"req-acme-1", "req-acme-2"}
    assert all(tr.tenant_id == "acme" for tr in acme_traces)

    limited = await store.list_traces("acme", limit=1)
    assert len(limited) == 1

    assert await store.list_traces("initech") == []

    export_path = tmp_path / "traces.jsonl"
    written = export_traces_jsonl(acme_traces, export_path)
    assert written == 2
    lines = [line for line in export_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 2
    parsed = [json.loads(line) for line in lines]
    assert {item["request_id"] for item in parsed} == {"req-acme-1", "req-acme-2"}


def _settings_no_env(**kwargs: Any) -> Settings:
    """Instantiate Settings without loading the workspace .env file."""
    init_kwargs: dict[str, Any] = {"_env_file": None, **kwargs}
    return Settings(**init_kwargs)


@pytest.mark.parametrize(
    "raw_value",
    ["", "   ", "\t", "none", "None", "NONE", "null", "NULL"],
)
def test_settings_project_spend_hard_cap_blank_and_null_strings_parse_to_none(
    raw_value: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Blank, whitespace, 'none', and 'null' strings for PROJECT_SPEND_HARD_CAP_USD parse to None."""
    monkeypatch.setenv("PROJECT_SPEND_HARD_CAP_USD", raw_value)
    settings = _settings_no_env()
    assert settings.project_spend_hard_cap_usd is None


def test_settings_project_spend_hard_cap_defaults_and_valid_numeric_strings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Settings defaults project_spend_hard_cap_usd to None while keeping rolling caps active."""
    for env_key in (
        "PROJECT_SPEND_HARD_CAP_USD",
        "MAX_REQUEST_BUDGET_USD",
        "TENANT_DAILY_BUDGET_USD",
        "DAILY_SPEND_CAP_USD",
    ):
        monkeypatch.delenv(env_key, raising=False)

    default_settings = _settings_no_env()
    assert default_settings.project_spend_hard_cap_usd is None
    assert default_settings.max_request_budget_usd == pytest.approx(0.05)
    assert default_settings.tenant_daily_budget_usd == pytest.approx(2.0)
    assert default_settings.daily_spend_cap_usd == pytest.approx(5.0)

    for raw_num, expected in (("25.00", 25.0), (" 25.00 ", 25.0), ("0.5", 0.5), ("100", 100.0)):
        monkeypatch.setenv("PROJECT_SPEND_HARD_CAP_USD", raw_num)
        configured = _settings_no_env()
        assert isinstance(configured.project_spend_hard_cap_usd, float)
        assert configured.project_spend_hard_cap_usd == pytest.approx(expected)

    explicit = _settings_no_env(project_spend_hard_cap_usd=25.0)
    assert explicit.project_spend_hard_cap_usd == pytest.approx(25.0)


@pytest.mark.parametrize(
    "bad_env_value",
    [
        "-5",
        "-0.01",
        "true",
        "false",
        "True",
        "False",
        "abc",
        "$25.00",
        "nan",
        "NaN",
        "inf",
        "-inf",
        "Infinity",
    ],
)
def test_settings_project_spend_hard_cap_rejects_invalid_env_strings(
    bad_env_value: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Invalid PROJECT_SPEND_HARD_CAP_USD env strings raise ValidationError."""
    monkeypatch.setenv("PROJECT_SPEND_HARD_CAP_USD", bad_env_value)
    with pytest.raises((ValidationError, ValueError)):
        _settings_no_env()


@pytest.mark.parametrize(
    "bad_value",
    [-5.0, -0.01, True, False, "not-numeric", float("nan"), float("inf"), float("-inf")],
)
def test_settings_project_spend_hard_cap_rejects_invalid_python_values(
    bad_value: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Invalid Python values (negative, bool, non-numeric, non-finite) raise ValidationError."""
    monkeypatch.delenv("PROJECT_SPEND_HARD_CAP_USD", raising=False)
    with pytest.raises((ValidationError, ValueError)):
        _settings_no_env(project_spend_hard_cap_usd=bad_value)


def test_budget_tracker_defaults_to_unbounded_project_cap_from_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Default BudgetTracker() uses None project hard cap when PROJECT_SPEND_HARD_CAP_USD is unset."""
    monkeypatch.delenv("PROJECT_SPEND_HARD_CAP_USD", raising=False)
    reset_settings()
    try:
        clean_settings = _settings_no_env()
        assert clean_settings.project_spend_hard_cap_usd is None
        monkeypatch.setattr("core.config.get_settings", lambda: clean_settings)
        monkeypatch.setattr("gateway.budgets.get_settings", lambda: clean_settings, raising=False)

        tracker = BudgetTracker()
        assert tracker.project_spend_hard_cap_usd is None

        status = tracker.get_status("acme")
        assert status.project_hard_cap_usd is None
        assert status.tenant_daily_limit_usd > 0.0
        assert status.global_daily_limit_usd > 0.0

        monkeypatch.setenv("PROJECT_SPEND_HARD_CAP_USD", "25.00")
        capped_settings = _settings_no_env()
        monkeypatch.setattr("core.config.get_settings", lambda: capped_settings)
        monkeypatch.setattr("gateway.budgets.get_settings", lambda: capped_settings, raising=False)

        capped_tracker = BudgetTracker()
        assert capped_tracker.project_spend_hard_cap_usd == pytest.approx(25.0)
        assert capped_tracker.get_status("acme").project_hard_cap_usd == pytest.approx(25.0)
    finally:
        monkeypatch.undo()
        reset_settings()


def test_budget_tracker_unbounded_project_cap_allows_cross_day_spend_past_25_while_enforcing_rolling_caps() -> (
    None
):
    """With project_spend_hard_cap_usd=None, cumulative spend past $25 succeeds across days while daily/request caps hold."""
    today = [date(2026, 12, 20)]
    tracker = BudgetTracker(
        max_request_budget_usd=2.50,
        tenant_daily_budget_usd=3.00,
        daily_spend_cap_usd=4.00,
        project_spend_hard_cap_usd=None,
        date_fn=lambda: today[0],
    )

    for day_offset in range(8):
        today[0] = date(2026, 12, 20) + timedelta(days=day_offset)

        # Pre-flight remains permitted after rollover even once cumulative spend passes $25.
        tracker.check_request_budget("acme", estimated_usd=0.0)

        with pytest.raises(BudgetExceededError) as req_exc:
            tracker.check_request_budget("acme", estimated_usd=2.51)
        assert req_exc.value.scope == "request"

        tracker.check_and_record("acme", 2.50)
        with pytest.raises(BudgetExceededError) as tenant_exc:
            tracker.check_and_record("acme", 0.51)
        assert tenant_exc.value.scope == "tenant_daily"

        tracker.check_and_record("globex", 1.50)
        with pytest.raises(BudgetExceededError) as global_exc:
            tracker.check_request_budget("initech", estimated_usd=0.0)
        assert global_exc.value.scope == "global_daily"

    end_status = tracker.get_status("acme")
    assert end_status.project_hard_cap_usd is None
    assert end_status.project_total_usd == pytest.approx(32.00)

    # Next-day rollover resets daily counters and continues allowing requests above $25 cumulative.
    today[0] = date(2026, 12, 28)
    tracker.check_request_budget("acme", estimated_usd=0.0)
    rollover_status = tracker.get_status("acme")
    assert rollover_status.tenant_daily_usd == 0.0
    assert rollover_status.global_daily_usd == 0.0
    assert rollover_status.project_total_usd == pytest.approx(32.00)
    assert rollover_status.project_hard_cap_usd is None

    tracker.check_and_record("acme", 1.00)
    assert tracker.get_status("acme").project_total_usd == pytest.approx(33.00)


async def test_budget_tracker_async_store_hydration_preserves_none_project_cap_past_25() -> None:
    """sync_from_store and check_and_record_async permit spend past $25 when project_spend_hard_cap_usd is None."""
    today = [date(2026, 12, 20)]
    store: Any = _InMemoryBudgetStore()
    tracker = BudgetTracker(
        max_request_budget_usd=5.00,
        tenant_daily_budget_usd=5.00,
        daily_spend_cap_usd=5.00,
        project_spend_hard_cap_usd=None,
        date_fn=lambda: today[0],
        store=store,
    )

    for day_offset in range(7):
        today[0] = date(2026, 12, 20) + timedelta(days=day_offset)
        await tracker.check_and_record_async("acme", 4.00)

    today[0] = date(2026, 12, 27)
    hydrated = BudgetTracker(
        max_request_budget_usd=5.00,
        tenant_daily_budget_usd=5.00,
        daily_spend_cap_usd=5.00,
        project_spend_hard_cap_usd=None,
        date_fn=lambda: today[0],
        store=store,
    )
    await hydrated.sync_from_store()

    status = hydrated.get_status("acme")
    assert status.project_hard_cap_usd is None
    assert status.project_total_usd == pytest.approx(28.00)

    hydrated.check_request_budget("acme", estimated_usd=0.0)
    await hydrated.check_and_record_async("acme", 1.00)
    assert hydrated.get_status("acme").project_total_usd == pytest.approx(29.00)


def test_budget_tracker_explicit_25_hard_cap_enforces_project_cap_across_days() -> None:
    """Opting into project_spend_hard_cap_usd=25.0 still blocks requests once cumulative spend hits $25 across days."""
    today = [date(2026, 12, 20)]
    tracker = BudgetTracker(
        max_request_budget_usd=5.00,
        tenant_daily_budget_usd=5.00,
        daily_spend_cap_usd=5.00,
        project_spend_hard_cap_usd=25.0,
        date_fn=lambda: today[0],
    )

    for day_offset in range(5):
        today[0] = date(2026, 12, 20) + timedelta(days=day_offset)
        tracker.check_and_record("acme", 5.00)

    # Even after daily rollover, cumulative $25.00 trips project_cap for all tenants.
    today[0] = date(2026, 12, 25)
    status = tracker.get_status("acme")
    assert status.tenant_daily_usd == 0.0
    assert status.global_daily_usd == 0.0
    assert status.project_total_usd == pytest.approx(25.00)
    assert status.project_hard_cap_usd == pytest.approx(25.00)

    with pytest.raises(BudgetExceededError) as pre_exc:
        tracker.check_request_budget("acme", estimated_usd=0.0)
    assert pre_exc.value.scope == "project_cap"

    with pytest.raises(BudgetExceededError) as rec_exc:
        tracker.check_and_record("globex", 0.01)
    assert rec_exc.value.scope == "project_cap"
