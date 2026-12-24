"""Blind specification tests for gateway.llm (LLMProviderManager / LLMService and GoogleLLMProvider)."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from core.config import get_settings, reset_settings
from gateway.exceptions import AtlasError, LLMValidationError
from gateway.llm.google_provider import GoogleLLMProvider
from gateway.llm.manager import LLMProviderManager, LLMService
from gateway.llm.models import ChatMessage, LLMResponse, LLMUsage
from gateway.llm.protocol import LLMProvider
from gateway.observability import ObservabilityEvent
from gateway.resilience import RetryPolicy
from tests.unit.agent.conftest import DummyLLMProvider


class _TransientLLMError(TimeoutError):
    """Transient retryable provider error."""

    retryable = True


class _FatalLLMError(AtlasError):
    """Non-retryable provider error."""

    def __init__(self, message: str) -> None:
        super().__init__(message, retryable=False)


class _FakeLLMProvider:
    """Controllable LLMProvider fake supporting completion, streaming, and transient faults."""

    def __init__(
        self,
        *,
        name: str = "fake-llm",
        model: str = "fake-chat-model",
        response_text: str = "Grounded answer from fake provider.",
        stream_chunks: list[str] | None = None,
        fail_times: int = 0,
        always_fail: bool = False,
    ) -> None:
        self._name = name
        self._model = model
        self.response_text = response_text
        self.stream_chunks = stream_chunks or ["Grounded ", "answer ", "stream."]
        self.fail_times = fail_times
        self.always_fail = always_fail
        self.complete_calls: list[dict[str, Any]] = []
        self.stream_calls: list[dict[str, Any]] = []
        self._attempts = 0

    @property
    def provider_name(self) -> str:
        return self._name

    @property
    def default_model(self) -> str:
        return self._model

    async def complete(
        self,
        messages: list[ChatMessage],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        response_schema: type[BaseModel] | None = None,
    ) -> LLMResponse:
        self._attempts += 1
        self.complete_calls.append(
            {
                "messages": list(messages),
                "model": model,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "response_schema": response_schema,
            }
        )
        if self.always_fail:
            raise _FatalLLMError("Simulated permanent LLM outage")
        if self._attempts <= self.fail_times:
            raise _TransientLLMError("Simulated transient 503 timeout")

        parsed: BaseModel | None = None
        if response_schema is not None:
            try:
                parsed = response_schema.model_validate_json(self.response_text)
            except ValidationError as exc:
                raise LLMValidationError(f"Schema validation failed: {exc}") from exc

        return LLMResponse(
            content=self.response_text,
            model=model or self._model,
            provider=self._name,
            usage=LLMUsage(prompt_tokens=24, completion_tokens=12, total_tokens=36),
            latency_ms=4.5,
            parsed=parsed,
        )

    async def stream(
        self,
        messages: list[ChatMessage],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> AsyncIterator[str]:
        self._attempts += 1
        self.stream_calls.append(
            {
                "messages": list(messages),
                "model": model,
                "temperature": temperature,
                "max_tokens": max_tokens,
            }
        )
        if self.always_fail:
            raise _FatalLLMError("Simulated permanent stream failure")
        if self._attempts <= self.fail_times:
            raise _TransientLLMError("Simulated transient stream error")
        for chunk in self.stream_chunks:
            yield chunk


def test_llm_models_and_protocol_contract() -> None:
    """ChatMessage, LLMUsage, LLMResponse, and LLMProvider protocol validate inputs cleanly."""
    msg = ChatMessage(role="user", content="What is the refund window?")
    assert msg.role == "user"
    assert msg.metadata == {}
    assert msg.pinned is False

    pinned_user = ChatMessage(role="user", content="Keep compute <= 100h", pinned=True)
    assert pinned_user.pinned is True

    with pytest.raises(ValidationError):
        ChatMessage(role="system", content="System prompt", pinned=True)

    with pytest.raises(ValidationError):
        ChatMessage.model_validate({"role": "moderator", "content": "Invalid role"})

    usage = LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15)
    assert usage.cost_usd == 0.0
    resp = LLMResponse(
        content="14 calendar days.",
        model="gemini-3.5-flash-lite",
        provider="google",
        usage=usage,
        latency_ms=12.0,
    )
    assert resp.usage.total_tokens == 15
    assert resp.provider == "google"

    provider: LLMProvider = _FakeLLMProvider()
    assert provider.provider_name == "fake-llm"
    assert provider.default_model == "fake-chat-model"


async def test_llm_manager_registration_routing_complete_and_stream() -> None:
    """LLMProviderManager (LLMService) routes completions and streams to registered providers."""
    assert LLMService is LLMProviderManager

    primary = _FakeLLMProvider(name="primary", model="primary-v1", response_text="Primary reply.")
    secondary = _FakeLLMProvider(
        name="secondary",
        model="secondary-v1",
        response_text="Secondary reply.",
        stream_chunks=["Sec ", "chunk ", "done."],
    )

    manager = LLMProviderManager(
        provider=primary,
        retry_policy=RetryPolicy(max_retries=0, initial_backoff=0.0, max_backoff=0.0, jitter=False),
    )
    manager.register_provider("secondary", secondary)

    assert manager.get_provider() is primary
    assert manager.get_provider("secondary") is secondary

    with pytest.raises((AtlasError, KeyError, ValueError)):
        manager.get_provider("nonexistent-provider")

    messages = [
        ChatMessage(role="system", content="Answer strictly from verified evidence."),
        ChatMessage(role="user", content="What is Acme's refund window?"),
    ]

    resp_default = await manager.complete(messages, temperature=0.1, max_tokens=256)
    assert resp_default.content == "Primary reply."
    assert resp_default.provider == "primary"
    assert len(primary.complete_calls) == 1
    assert primary.complete_calls[0]["temperature"] == 0.1
    assert primary.complete_calls[0]["max_tokens"] == 256

    resp_secondary = await manager.complete(messages, provider="secondary", model="override-model")
    assert resp_secondary.content == "Secondary reply."
    assert resp_secondary.model == "override-model"
    assert len(secondary.complete_calls) == 1

    streamed: list[str] = []
    async for token in manager.stream(messages, provider="secondary"):
        streamed.append(token)
    assert streamed == ["Sec ", "chunk ", "done."]

    with pytest.raises((AtlasError, ValueError)):
        await manager.complete([])


async def test_llm_manager_retries_transient_errors_and_propagates_persistent_failure() -> None:
    """RetryPolicy retries transient provider errors and propagates persistent failures."""
    transient_provider = _FakeLLMProvider(fail_times=2, response_text="Recovered after retry.")
    manager = LLMProviderManager(
        provider=transient_provider,
        retry_policy=RetryPolicy(max_retries=3, initial_backoff=0.0, max_backoff=0.0, jitter=False),
    )

    messages = [ChatMessage(role="user", content="Check ACME-OTA-412 recovery.")]
    resp = await manager.complete(messages)
    assert resp.content == "Recovered after retry."
    assert len(transient_provider.complete_calls) == 3

    fatal_provider = _FakeLLMProvider(always_fail=True)
    fatal_manager = LLMProviderManager(
        provider=fatal_provider,
        retry_policy=RetryPolicy(max_retries=2, initial_backoff=0.0, max_backoff=0.0, jitter=False),
    )
    with pytest.raises((AtlasError, RuntimeError, TimeoutError)):
        await fatal_manager.complete(messages)


async def test_google_llm_provider_uses_config_model_completes_and_streams(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GoogleLLMProvider reads configured chat_model and handles complete + stream via genai.Client."""
    captured_complete: list[dict[str, Any]] = []
    captured_stream: list[dict[str, Any]] = []

    class _FakeAsyncModelsAPI:
        async def generate_content(
            self,
            *,
            model: str,
            contents: Any,
            config: Any = None,
        ) -> Any:
            captured_complete.append({"model": model, "contents": contents, "config": config})
            return SimpleNamespace(
                text="Acme active refund window is 14 calendar days [acme-refund-v2].",
                usage_metadata=SimpleNamespace(
                    prompt_token_count=42,
                    candidates_token_count=14,
                    total_token_count=56,
                ),
            )

        async def generate_content_stream(
            self,
            *,
            model: str,
            contents: Any,
            config: Any = None,
        ) -> AsyncIterator[Any]:
            captured_stream.append({"model": model, "contents": contents, "config": config})

            async def _gen() -> AsyncIterator[Any]:
                for part in ("Acme ", "refund ", "is 14 days."):
                    yield SimpleNamespace(text=part)

            return _gen()

    fake_client: Any = SimpleNamespace(aio=SimpleNamespace(models=_FakeAsyncModelsAPI()))

    monkeypatch.setenv("CHAT_MODEL", "custom-gemini-chat-from-env")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    reset_settings()
    try:
        settings = get_settings()
        assert settings.chat_model == "custom-gemini-chat-from-env"

        provider = GoogleLLMProvider(client=fake_client)
        assert provider.default_model == "custom-gemini-chat-from-env"

        messages = [
            ChatMessage(role="system", content="You are Atlas Support Copilot."),
            ChatMessage(role="user", content="What is the active Acme refund window?"),
        ]

        response = await provider.complete(messages, temperature=0.2, max_tokens=300)
        assert isinstance(response, LLMResponse)
        assert response.model == "custom-gemini-chat-from-env"
        assert "14 calendar days" in response.content
        assert response.usage.prompt_tokens == 42
        assert response.usage.completion_tokens == 14
        assert response.usage.total_tokens == 56
        assert response.usage.cost_usd > 0.0
        assert len(captured_complete) == 1
        assert captured_complete[0]["model"] == "custom-gemini-chat-from-env"

        stream_parts: list[str] = []
        async for chunk in provider.stream(messages):
            stream_parts.append(chunk)
        assert "".join(stream_parts) == "Acme refund is 14 days."
        assert len(captured_stream) == 1
    finally:
        reset_settings()


class _StructuredAnswer(BaseModel):
    answer: str
    sufficient_context: bool = True


async def test_google_llm_provider_and_manager_response_schema_parsing_and_cost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """response_schema parses valid JSON into LLMResponse.parsed and raises LLMValidationError on invalid JSON."""
    payloads = [
        '{"answer": "14 days", "sufficient_context": true}',
        "not-valid-json-for-schema",
    ]

    class _SchemaModelsAPI:
        async def generate_content(
            self,
            *,
            model: str,
            contents: Any,
            config: Any = None,
        ) -> Any:
            del model, contents, config
            return SimpleNamespace(
                text=payloads.pop(0),
                usage_metadata=SimpleNamespace(
                    prompt_token_count=1000,
                    candidates_token_count=200,
                    total_token_count=1200,
                ),
            )

    fake_client: Any = SimpleNamespace(aio=SimpleNamespace(models=_SchemaModelsAPI()))
    monkeypatch.setenv("CHAT_MODEL", "gemini-3.5-flash-lite")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    reset_settings()
    try:
        provider = GoogleLLMProvider(client=fake_client)
        manager = LLMProviderManager(
            provider=provider,
            retry_policy=RetryPolicy(
                max_retries=0, initial_backoff=0.0, max_backoff=0.0, jitter=False
            ),
        )
        msgs = [ChatMessage(role="user", content="What is the refund window?")]

        ok_resp = await manager.complete(msgs, response_schema=_StructuredAnswer)
        assert isinstance(ok_resp.parsed, _StructuredAnswer)
        assert ok_resp.parsed.answer == "14 days"
        assert ok_resp.parsed.sufficient_context is True
        assert ok_resp.usage.cost_usd > 0.0

        with pytest.raises(LLMValidationError):
            await manager.complete(msgs, response_schema=_StructuredAnswer)
    finally:
        reset_settings()


async def test_google_llm_provider_and_manager_stream_usage_cost_and_logging(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """GoogleLLMProvider.stream and LLMProviderManager.stream capture usage_metadata, compute cost, and log."""

    class _StreamUsageModelsAPI:
        async def generate_content_stream(
            self,
            *,
            model: str,
            contents: Any,
            config: Any = None,
        ) -> AsyncIterator[Any]:
            del model, contents, config

            async def _gen() -> AsyncIterator[Any]:
                yield SimpleNamespace(text="Acme ", usage_metadata=None)
                yield SimpleNamespace(
                    text="refund is 14 days.",
                    usage_metadata=SimpleNamespace(
                        prompt_token_count=120,
                        candidates_token_count=30,
                        total_token_count=150,
                    ),
                )

            return _gen()

    fake_client: Any = SimpleNamespace(aio=SimpleNamespace(models=_StreamUsageModelsAPI()))
    monkeypatch.setenv("CHAT_MODEL", "gemini-3.5-flash-lite")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    reset_settings()
    try:
        provider = GoogleLLMProvider(client=fake_client)
        manager = LLMProviderManager(
            provider=provider,
            retry_policy=RetryPolicy(
                max_retries=0, initial_backoff=0.0, max_backoff=0.0, jitter=False
            ),
        )
        msgs = [ChatMessage(role="user", content="What is the refund window?")]

        chunks: list[str] = []
        with caplog.at_level(logging.INFO):
            async for delta in manager.stream(msgs):
                chunks.append(delta)

        assert "".join(chunks) == "Acme refund is 14 days."
        assert provider.last_stream_usage is not None
        assert provider.last_stream_usage.prompt_tokens == 120
        assert provider.last_stream_usage.completion_tokens == 30
        assert provider.last_stream_usage.total_tokens == 150
        assert provider.last_stream_usage.cost_usd > 0.0

        assert manager.last_stream_usage is not None
        assert manager.last_stream_usage.prompt_tokens == 120
        assert manager.last_stream_usage.completion_tokens == 30
        assert manager.last_stream_usage.total_tokens == 150
        assert manager.last_stream_usage.cost_usd > 0.0

        stream_event = ObservabilityEvent.LLM_STREAM_SUCCESS
        matching = [
            rec
            for rec in caplog.records
            if getattr(rec, "event", None) in {stream_event, getattr(stream_event, "value", None)}
        ]
        assert len(matching) == 1
        rec = matching[0]
        assert getattr(rec, "prompt_tokens", None) == 120
        assert getattr(rec, "completion_tokens", None) == 30
        assert getattr(rec, "total_tokens", None) == 150
        assert getattr(rec, "cost_usd", 0.0) > 0.0
    finally:
        reset_settings()


def test_llm_manager_default_and_disabled_circuit_breaker_lifecycle() -> None:
    """LLMProviderManager initializes a default circuit_breaker unless circuit_breaker=None disables it."""
    default_manager = LLMProviderManager(provider=DummyLLMProvider())
    assert default_manager.circuit_breaker is not None

    disabled_manager = LLMProviderManager(provider=DummyLLMProvider(), circuit_breaker=None)
    assert disabled_manager.circuit_breaker is None
