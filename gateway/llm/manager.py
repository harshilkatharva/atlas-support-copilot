"""Provider-managed LLM gateway with retries, streaming, and redacting logs."""

from __future__ import annotations

import contextlib
import inspect
import logging
import time
from collections.abc import AsyncIterator
from typing import Any

from pydantic import BaseModel, ValidationError

from core.config import get_settings
from gateway.exceptions import (
    LLMError,
    LLMProviderError,
    LLMTimeoutError,
    LLMValidationError,
)
from gateway.observability import ObservabilityEvent, get_logger, safe_log
from gateway.pricing import PricingCalculator
from gateway.resilience import RetryPolicy, execute_with_retry

from .google_provider import GoogleLLMProvider
from .models import ChatMessage, LLMResponse, LLMUsage
from .protocol import LLMProvider

_logger = get_logger("atlas.gateway.llm")


class LLMProviderManager:
    """Registry and single gateway entry point for chat completion and streaming providers."""

    def __init__(
        self,
        provider: LLMProvider | str | None = None,
        *,
        providers: dict[str, LLMProvider] | None = None,
        default_provider: str | None = None,
        model: str | None = None,
        temperature: float | None = None,
        retry_policy: RetryPolicy | None = None,
        pricing_calculator: PricingCalculator | None = None,
    ) -> None:
        settings = get_settings()
        self.model: str = str(model or settings.chat_model)
        self.temperature: float = float(
            temperature if temperature is not None else settings.llm_temperature
        )
        self.pricing_calculator = pricing_calculator or PricingCalculator()
        self.last_stream_usage: LLMUsage | None = None

        self.providers: dict[str, LLMProvider] = {}
        self.default_provider: str | None = default_provider

        if providers is not None:
            for name, prov in providers.items():
                self.register_provider(name, prov)

        if provider is not None:
            if isinstance(provider, str):
                self.default_provider = provider.strip() or settings.llm_provider
                if self.default_provider not in self.providers:
                    self._init_default_providers()
            else:
                prov_name = getattr(provider, "provider_name", "custom")
                self.register_provider(prov_name, provider)
                self.default_provider = prov_name
        elif not self.providers:
            self._init_default_providers()

        if self.default_provider is None:
            self.default_provider = (
                "google"
                if "google" in self.providers
                else next(iter(self.providers), settings.llm_provider)
            )

        self.retry_policy = retry_policy or RetryPolicy(
            max_retries=settings.llm_max_retries,
            timeout_seconds=settings.llm_timeout_seconds,
        )

    def _init_default_providers(self) -> dict[str, LLMProvider]:
        with contextlib.suppress(Exception):
            google_provider = GoogleLLMProvider(
                model=self.model,
                temperature=self.temperature,
            )
            self.register_provider("google", google_provider)
        return self.providers

    def register_provider(self, name: str, provider: LLMProvider) -> None:
        """Register or replace an LLM provider adapter under `name`."""
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("Provider name cannot be empty.")
        self.providers[clean_name] = provider
        if self.default_provider is None:
            self.default_provider = clean_name

    def get_provider(self, name: str | None = None) -> LLMProvider:
        """Resolve a registered LLM provider by name or configured default."""
        settings = get_settings()
        target = (name or self.default_provider or settings.llm_provider).strip()
        resolved = self.providers.get(target)
        if resolved is None and target == "gemini":
            resolved = self.providers.get("google")

        if resolved is None:
            if target in {"google", "gemini"}:
                google_provider = GoogleLLMProvider(
                    model=self.model,
                    temperature=self.temperature,
                )
                self.register_provider("google", google_provider)
                return google_provider
            raise LLMProviderError(target, f"LLM provider '{target}' is not registered.")
        return resolved

    @property
    def provider(self) -> LLMProvider:
        """Return the currently active default LLM provider."""
        return self.get_provider()

    async def complete(
        self,
        messages: list[ChatMessage],
        *,
        provider: str | None = None,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        response_schema: type[BaseModel] | None = None,
    ) -> LLMResponse:
        """Execute a chat completion through the selected provider with retries."""
        if not messages:
            raise LLMValidationError("messages cannot be empty.")

        active_provider = self.get_provider(provider)
        target_model = str(model or self.model)
        start_time = time.perf_counter()

        safe_log(
            _logger,
            logging.INFO,
            "Starting LLM completion request",
            event=ObservabilityEvent.LLM_REQUEST_START,
            provider=active_provider.provider_name,
            model=target_model,
            message_count=len(messages),
            has_response_schema=response_schema is not None,
        )

        supports_schema = (
            "response_schema" in inspect.signature(active_provider.complete).parameters
        )

        async def _call() -> LLMResponse:
            call_kwargs: dict[str, Any] = {
                "model": target_model,
                "temperature": temperature if temperature is not None else self.temperature,
                "max_tokens": max_tokens,
            }
            if response_schema is not None and supports_schema:
                call_kwargs["response_schema"] = response_schema
            return await active_provider.complete(messages, **call_kwargs)

        def _on_retry(attempt: int, exc: Exception, delay: float) -> None:
            safe_log(
                _logger,
                logging.WARNING,
                f"Retrying LLM request ({attempt}/{self.retry_policy.max_retries}): {exc}",
                event=ObservabilityEvent.LLM_RETRY,
                provider=active_provider.provider_name,
                model=target_model,
                attempt=attempt,
                delay_seconds=round(delay, 3),
            )

        try:
            response = await execute_with_retry(
                _call,
                self.retry_policy,
                on_retry=_on_retry,
                timeout_exception_class=LLMTimeoutError,
            )
            if response_schema is not None and response.parsed is None and response.content.strip():
                with contextlib.suppress(ValidationError, ValueError):
                    response.parsed = response_schema.model_validate_json(response.content)

            if response.usage.cost_usd == 0.0 and (
                response.usage.prompt_tokens > 0 or response.usage.completion_tokens > 0
            ):
                response.usage.cost_usd = self.pricing_calculator.calculate_cost(
                    response.model or target_model,
                    response.usage.prompt_tokens,
                    response.usage.completion_tokens,
                )

            latency_ms = round((time.perf_counter() - start_time) * 1000, 2)
            safe_log(
                _logger,
                logging.INFO,
                "Completed LLM completion request",
                event=ObservabilityEvent.LLM_REQUEST_SUCCESS,
                provider=active_provider.provider_name,
                model=response.model,
                prompt_tokens=response.usage.prompt_tokens,
                completion_tokens=response.usage.completion_tokens,
                total_tokens=response.usage.total_tokens,
                cost_usd=response.usage.cost_usd,
                latency_ms=latency_ms,
            )
            return response
        except Exception as err:
            latency_ms = round((time.perf_counter() - start_time) * 1000, 2)
            error_event = (
                ObservabilityEvent.LLM_TIMEOUT
                if isinstance(err, LLMTimeoutError)
                else ObservabilityEvent.LLM_REQUEST_FAILED
            )
            safe_log(
                _logger,
                logging.ERROR,
                f"LLM completion request failed: {err}",
                event=error_event,
                provider=active_provider.provider_name,
                model=target_model,
                latency_ms=latency_ms,
            )
            raise

    async def stream(
        self,
        messages: list[ChatMessage],
        *,
        provider: str | None = None,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> AsyncIterator[str]:
        """Stream incremental text chunks from the selected LLM provider."""
        if not messages:
            raise LLMValidationError("messages cannot be empty.")

        active_provider = self.get_provider(provider)
        target_model = str(model or self.model)
        start_time = time.perf_counter()

        self.last_stream_usage = None
        if hasattr(active_provider, "last_stream_usage"):
            active_provider.last_stream_usage = None

        safe_log(
            _logger,
            logging.INFO,
            "Starting LLM stream request",
            event=ObservabilityEvent.LLM_STREAM_START,
            provider=active_provider.provider_name,
            model=target_model,
            message_count=len(messages),
        )

        try:
            raw_stream: Any = active_provider.stream(
                messages,
                model=target_model,
                temperature=temperature if temperature is not None else self.temperature,
                max_tokens=max_tokens,
            )
            async for delta in raw_stream:
                if delta:
                    yield str(delta)

            stream_usage = getattr(active_provider, "last_stream_usage", None)
            if isinstance(stream_usage, LLMUsage):
                if stream_usage.cost_usd == 0.0 and (
                    stream_usage.prompt_tokens > 0 or stream_usage.completion_tokens > 0
                ):
                    stream_usage.cost_usd = self.pricing_calculator.calculate_cost(
                        target_model,
                        stream_usage.prompt_tokens,
                        stream_usage.completion_tokens,
                    )
                resolved_usage = stream_usage
            else:
                resolved_usage = LLMUsage()
            self.last_stream_usage = resolved_usage

            latency_ms = round((time.perf_counter() - start_time) * 1000, 2)
            safe_log(
                _logger,
                logging.INFO,
                "Completed LLM stream request",
                event=ObservabilityEvent.LLM_STREAM_SUCCESS,
                provider=active_provider.provider_name,
                model=target_model,
                prompt_tokens=resolved_usage.prompt_tokens,
                completion_tokens=resolved_usage.completion_tokens,
                total_tokens=resolved_usage.total_tokens,
                cost_usd=resolved_usage.cost_usd,
                latency_ms=latency_ms,
            )
        except LLMError:
            latency_ms = round((time.perf_counter() - start_time) * 1000, 2)
            safe_log(
                _logger,
                logging.ERROR,
                "LLM stream request failed",
                event=ObservabilityEvent.LLM_STREAM_FAILED,
                provider=active_provider.provider_name,
                model=target_model,
                latency_ms=latency_ms,
            )
            raise
        except Exception as err:
            latency_ms = round((time.perf_counter() - start_time) * 1000, 2)
            safe_log(
                _logger,
                logging.ERROR,
                f"LLM stream request failed: {err}",
                event=ObservabilityEvent.LLM_STREAM_FAILED,
                provider=active_provider.provider_name,
                model=target_model,
                latency_ms=latency_ms,
            )
            raise LLMProviderError(active_provider.provider_name, str(err)) from err


LLMService = LLMProviderManager

__all__ = [
    "LLMProviderManager",
    "LLMService",
]
