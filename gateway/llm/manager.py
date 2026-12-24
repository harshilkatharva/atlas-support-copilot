"""Provider-managed LLM gateway with circuit breaker, fallback, retries, and redacting logs."""

from __future__ import annotations

import contextlib
import inspect
import logging
import time
from collections.abc import AsyncIterator
from typing import Any

from pydantic import BaseModel, ValidationError

from core.config import get_settings
from gateway.circuit_breaker import CircuitBreaker
from gateway.exceptions import (
    AtlasError,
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
from .ollama_provider import OllamaLLMProvider
from .protocol import LLMProvider

_DEFAULT_CIRCUIT_BREAKER: Any = object()
_logger = get_logger("atlas.gateway.llm")


class LLMProviderManager:
    """Registry and single gateway entry point with circuit breaker and local fallback."""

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
        circuit_breaker: CircuitBreaker | None = _DEFAULT_CIRCUIT_BREAKER,
        fallback_provider: str | None = None,
        fallback_model: str | None = None,
    ) -> None:
        settings = get_settings()
        self.model: str = str(model or settings.chat_model)
        self.temperature: float = float(
            temperature if temperature is not None else settings.llm_temperature
        )
        self.pricing_calculator = pricing_calculator or PricingCalculator()
        self.circuit_breaker: CircuitBreaker | None = (
            CircuitBreaker() if circuit_breaker is _DEFAULT_CIRCUIT_BREAKER else circuit_breaker
        )
        self.fallback_provider: str = (
            fallback_provider if fallback_provider is not None else settings.fallback_provider
        ).strip()
        self.fallback_model: str = str(
            fallback_model if fallback_model is not None else settings.fallback_model
        )
        self.last_stream_usage: LLMUsage | None = None
        self.last_stream_model: str | None = None
        self.last_stream_provider: str | None = None
        self.last_stream_fallback_used: bool = False

        self.providers: dict[str, LLMProvider] = {}
        self.default_provider: str | None = default_provider

        raw_pref = settings.llm_provider.strip().lower()
        preferred = "google" if raw_pref in {"gemini", "google"} else raw_pref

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
            if preferred in self.providers:
                self.default_provider = preferred

        if self.default_provider is None:
            self.default_provider = (
                preferred
                if preferred in self.providers
                else (
                    "google"
                    if "google" in self.providers
                    else next(iter(self.providers), preferred or "google")
                )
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
        with contextlib.suppress(Exception):
            ollama_provider = OllamaLLMProvider(
                model=self.fallback_model,
                temperature=self.temperature,
            )
            self.register_provider("ollama", ollama_provider)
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
            if target == "ollama":
                ollama_provider = OllamaLLMProvider(
                    model=self.fallback_model,
                    temperature=self.temperature,
                )
                self.register_provider("ollama", ollama_provider)
                return ollama_provider
            raise LLMProviderError(target, f"LLM provider '{target}' is not registered.")
        return resolved

    @property
    def provider(self) -> LLMProvider:
        """Return the currently active default LLM provider."""
        return self.get_provider()

    def _get_fallback_provider_instance(self, active_name: str) -> LLMProvider | None:
        fb_name = self.fallback_provider
        if not fb_name or fb_name == active_name:
            return None
        return self.providers.get(fb_name)

    def _finalize_response(
        self,
        response: LLMResponse,
        *,
        target_model: str,
        response_schema: type[BaseModel] | None,
        fallback_used: bool,
    ) -> LLMResponse:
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

        if fallback_used and not response.fallback_used:
            response.fallback_used = True
        return response

    async def _invoke_provider_once(
        self,
        prov: LLMProvider,
        messages: list[ChatMessage],
        *,
        target_model: str,
        temperature: float | None,
        max_tokens: int | None,
        response_schema: type[BaseModel] | None,
    ) -> LLMResponse:
        supports_schema = "response_schema" in inspect.signature(prov.complete).parameters
        call_kwargs: dict[str, Any] = {
            "model": target_model,
            "temperature": temperature if temperature is not None else self.temperature,
            "max_tokens": max_tokens,
        }
        if response_schema is not None and supports_schema:
            call_kwargs["response_schema"] = response_schema
        return await prov.complete(messages, **call_kwargs)

    async def _run_fallback_complete(
        self,
        fallback_prov: LLMProvider,
        messages: list[ChatMessage],
        *,
        reason: str,
        temperature: float | None,
        max_tokens: int | None,
        response_schema: type[BaseModel] | None,
        start_time: float,
        primary_error: Exception | None = None,
    ) -> LLMResponse:
        fb_model = self.fallback_model or getattr(fallback_prov, "default_model", self.model)
        safe_log(
            _logger,
            logging.WARNING,
            f"Routing LLM completion to fallback '{fallback_prov.provider_name}' ({reason})",
            event=ObservabilityEvent.LLM_FALLBACK_USED,
            provider=fallback_prov.provider_name,
            model=fb_model,
            reason=reason,
        )
        try:
            response = await self._invoke_provider_once(
                fallback_prov,
                messages,
                target_model=fb_model,
                temperature=temperature,
                max_tokens=max_tokens,
                response_schema=response_schema,
            )
        except Exception as fb_err:
            safe_log(
                _logger,
                logging.WARNING,
                f"Fallback provider '{fallback_prov.provider_name}' unavailable: {fb_err}",
                event=ObservabilityEvent.LLM_REQUEST_FAILED,
                provider=fallback_prov.provider_name,
                model=fb_model,
            )
            if primary_error is not None:
                raise primary_error from fb_err
            raise
        finalized = self._finalize_response(
            response,
            target_model=fb_model,
            response_schema=response_schema,
            fallback_used=True,
        )
        latency_ms = round((time.perf_counter() - start_time) * 1000, 2)
        safe_log(
            _logger,
            logging.INFO,
            "Completed LLM completion via fallback provider",
            event=ObservabilityEvent.LLM_REQUEST_SUCCESS,
            provider=finalized.provider,
            model=finalized.model,
            prompt_tokens=finalized.usage.prompt_tokens,
            completion_tokens=finalized.usage.completion_tokens,
            total_tokens=finalized.usage.total_tokens,
            cost_usd=finalized.usage.cost_usd,
            fallback_used=True,
            latency_ms=latency_ms,
        )
        return finalized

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
        """Execute a chat completion through the selected provider with retries and fallback."""
        if not messages:
            raise LLMValidationError("messages cannot be empty.")

        active_provider = self.get_provider(provider)
        target_model = str(model or self.model)
        start_time = time.perf_counter()
        fallback_prov = (
            self._get_fallback_provider_instance(active_provider.provider_name)
            if provider is None
            else None
        )

        if (
            provider is None
            and self.circuit_breaker is not None
            and fallback_prov is not None
            and not self.circuit_breaker.allow_request()
        ):
            safe_log(
                _logger,
                logging.WARNING,
                "Circuit breaker is open; bypassing primary LLM provider",
                event=ObservabilityEvent.CIRCUIT_BREAKER_OPEN,
                provider=active_provider.provider_name,
                fallback_provider=fallback_prov.provider_name,
            )
            return await self._run_fallback_complete(
                fallback_prov,
                messages,
                reason="circuit_open",
                temperature=temperature,
                max_tokens=max_tokens,
                response_schema=response_schema,
                start_time=start_time,
            )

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

        async def _call() -> LLMResponse:
            return await self._invoke_provider_once(
                active_provider,
                messages,
                target_model=target_model,
                temperature=temperature,
                max_tokens=max_tokens,
                response_schema=response_schema,
            )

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

        attempts_budget = max(self.retry_policy.max_retries, 0) + 1
        overall_window = max(
            (self.retry_policy.timeout_seconds * attempts_budget)
            + (self.retry_policy.max_backoff * max(self.retry_policy.max_retries, 0))
            + 1.0,
            self.retry_policy.timeout_seconds + 1.0,
        )
        deadline = time.monotonic() + overall_window

        try:
            response = await execute_with_retry(
                _call,
                self.retry_policy,
                deadline=deadline,
                on_retry=_on_retry,
                timeout_exception_class=LLMTimeoutError,
            )
            if self.circuit_breaker is not None and provider is None:
                prev_state = self.circuit_breaker.state
                self.circuit_breaker.record_success()
                if prev_state != "closed":
                    safe_log(
                        _logger,
                        logging.INFO,
                        "Primary LLM circuit breaker closed after healthy response",
                        event=ObservabilityEvent.CIRCUIT_BREAKER_CLOSED,
                        provider=active_provider.provider_name,
                    )

            finalized = self._finalize_response(
                response,
                target_model=target_model,
                response_schema=response_schema,
                fallback_used=False,
            )
            latency_ms = round((time.perf_counter() - start_time) * 1000, 2)
            safe_log(
                _logger,
                logging.INFO,
                "Completed LLM completion request",
                event=ObservabilityEvent.LLM_REQUEST_SUCCESS,
                provider=finalized.provider,
                model=finalized.model,
                prompt_tokens=finalized.usage.prompt_tokens,
                completion_tokens=finalized.usage.completion_tokens,
                total_tokens=finalized.usage.total_tokens,
                cost_usd=finalized.usage.cost_usd,
                fallback_used=finalized.fallback_used,
                latency_ms=latency_ms,
            )
            return finalized
        except Exception as err:
            is_retryable_fail = isinstance(
                err, (LLMTimeoutError, LLMProviderError, AtlasError)
            ) and not isinstance(err, LLMValidationError)
            if provider is None and self.circuit_breaker is not None and is_retryable_fail:
                was_open = self.circuit_breaker.state == "open"
                self.circuit_breaker.record_failure()
                if not was_open and self.circuit_breaker.state == "open":
                    safe_log(
                        _logger,
                        logging.WARNING,
                        f"Opened primary LLM circuit breaker after failure: {err}",
                        event=ObservabilityEvent.CIRCUIT_BREAKER_OPEN,
                        provider=active_provider.provider_name,
                    )

            if provider is None and fallback_prov is not None and is_retryable_fail:
                return await self._run_fallback_complete(
                    fallback_prov,
                    messages,
                    reason=str(err),
                    temperature=temperature,
                    max_tokens=max_tokens,
                    response_schema=response_schema,
                    start_time=start_time,
                    primary_error=err,
                )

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
        """Stream incremental text chunks, failing over cleanly to fallback if circuit is open."""
        if not messages:
            raise LLMValidationError("messages cannot be empty.")

        active_provider = self.get_provider(provider)
        target_model = str(model or self.model)
        start_time = time.perf_counter()
        fallback_prov = (
            self._get_fallback_provider_instance(active_provider.provider_name)
            if provider is None
            else None
        )

        self.last_stream_usage = None
        if hasattr(active_provider, "last_stream_usage"):
            active_provider.last_stream_usage = None

        use_provider = active_provider
        use_model = target_model
        fallback_used = False
        self.last_stream_usage = None
        self.last_stream_model = use_model
        self.last_stream_provider = use_provider.provider_name
        self.last_stream_fallback_used = False

        if (
            provider is None
            and self.circuit_breaker is not None
            and fallback_prov is not None
            and not self.circuit_breaker.allow_request()
        ):
            use_provider = fallback_prov
            use_model = self.fallback_model or getattr(fallback_prov, "default_model", target_model)
            fallback_used = True
            safe_log(
                _logger,
                logging.WARNING,
                "Circuit breaker is open; streaming from fallback provider",
                event=ObservabilityEvent.LLM_FALLBACK_USED,
                provider=use_provider.provider_name,
                model=use_model,
                reason="circuit_open",
            )

        safe_log(
            _logger,
            logging.INFO,
            "Starting LLM stream request",
            event=ObservabilityEvent.LLM_STREAM_START,
            provider=use_provider.provider_name,
            model=use_model,
            message_count=len(messages),
        )

        emitted_any = False
        try:
            raw_stream: Any = use_provider.stream(
                messages,
                model=use_model,
                temperature=temperature if temperature is not None else self.temperature,
                max_tokens=max_tokens,
            )
            async for delta in raw_stream:
                if delta:
                    emitted_any = True
                    yield str(delta)

            if not fallback_used and self.circuit_breaker is not None and provider is None:
                self.circuit_breaker.record_success()
        except Exception as err:
            if (
                not emitted_any
                and not fallback_used
                and provider is None
                and fallback_prov is not None
                and not isinstance(err, LLMValidationError)
            ):
                if self.circuit_breaker is not None:
                    self.circuit_breaker.record_failure()
                fb_model = self.fallback_model or getattr(
                    fallback_prov, "default_model", target_model
                )
                safe_log(
                    _logger,
                    logging.WARNING,
                    f"Primary stream failed; failing over to '{fallback_prov.provider_name}': {err}",
                    event=ObservabilityEvent.LLM_FALLBACK_USED,
                    provider=fallback_prov.provider_name,
                    model=fb_model,
                    reason=str(err),
                )
                use_provider = fallback_prov
                use_model = fb_model
                fallback_used = True
                fb_emitted = False
                try:
                    async for delta in fallback_prov.stream(
                        messages,
                        model=fb_model,
                        temperature=temperature if temperature is not None else self.temperature,
                        max_tokens=max_tokens,
                    ):
                        if delta:
                            fb_emitted = True
                            yield str(delta)
                except Exception as fb_err:
                    safe_log(
                        _logger,
                        logging.WARNING,
                        f"Fallback stream provider '{fallback_prov.provider_name}' unavailable: {fb_err}",
                        event=ObservabilityEvent.LLM_STREAM_FAILED,
                        provider=fallback_prov.provider_name,
                        model=fb_model,
                    )
                    if not fb_emitted:
                        if isinstance(err, LLMError):
                            raise err from fb_err
                        raise LLMProviderError(active_provider.provider_name, str(err)) from fb_err
                    raise
            else:
                latency_ms = round((time.perf_counter() - start_time) * 1000, 2)
                safe_log(
                    _logger,
                    logging.ERROR,
                    f"LLM stream request failed: {err}",
                    event=ObservabilityEvent.LLM_STREAM_FAILED,
                    provider=use_provider.provider_name,
                    model=use_model,
                    latency_ms=latency_ms,
                )
                if isinstance(err, LLMError):
                    raise
                raise LLMProviderError(use_provider.provider_name, str(err)) from err

        stream_usage = getattr(use_provider, "last_stream_usage", None)
        if isinstance(stream_usage, LLMUsage):
            if stream_usage.cost_usd == 0.0 and (
                stream_usage.prompt_tokens > 0 or stream_usage.completion_tokens > 0
            ):
                stream_usage.cost_usd = self.pricing_calculator.calculate_cost(
                    use_model,
                    stream_usage.prompt_tokens,
                    stream_usage.completion_tokens,
                )
            resolved_usage = stream_usage
        else:
            resolved_usage = LLMUsage()
        self.last_stream_usage = resolved_usage
        self.last_stream_model = use_model
        self.last_stream_provider = use_provider.provider_name
        self.last_stream_fallback_used = fallback_used

        latency_ms = round((time.perf_counter() - start_time) * 1000, 2)
        safe_log(
            _logger,
            logging.INFO,
            "Completed LLM stream request",
            event=ObservabilityEvent.LLM_STREAM_SUCCESS,
            provider=use_provider.provider_name,
            model=use_model,
            prompt_tokens=resolved_usage.prompt_tokens,
            completion_tokens=resolved_usage.completion_tokens,
            total_tokens=resolved_usage.total_tokens,
            cost_usd=resolved_usage.cost_usd,
            fallback_used=fallback_used,
            latency_ms=latency_ms,
        )


LLMService = LLMProviderManager

__all__ = [
    "LLMProviderManager",
    "LLMService",
]
