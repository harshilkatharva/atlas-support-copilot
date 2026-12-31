"""Google Gemini LLM provider adapter using the official google-genai SDK."""

from __future__ import annotations

import inspect
import time
from collections.abc import AsyncIterator
from typing import Any

from google import genai
from google.genai import types
from pydantic import BaseModel, ValidationError

from core.config import get_settings
from gateway.exceptions import LLMProviderError, LLMValidationError
from gateway.pricing import PricingCalculator

from .models import ChatMessage, LLMResponse, LLMUsage, format_chat_message_content


def _build_contents_and_system(
    messages: list[ChatMessage],
) -> tuple[list[types.Content], str | None]:
    """Convert ChatMessage list into google-genai Content items and system_instruction."""
    if not messages:
        raise LLMValidationError("messages cannot be empty.")

    system_parts: list[str] = []
    contents: list[types.Content] = []
    for msg in messages:
        if msg.role == "system":
            if msg.content.strip():
                system_parts.append(msg.content.strip())
            continue
        gemini_role = "model" if msg.role == "assistant" else "user"
        contents.append(
            types.Content(
                role=gemini_role,
                parts=[types.Part.from_text(text=format_chat_message_content(msg))],
            )
        )

    if not contents:
        contents.append(
            types.Content(
                role="user",
                parts=[types.Part.from_text(text=" ")],
            )
        )

    system_instruction = "\n\n".join(system_parts) if system_parts else None
    return contents, system_instruction


def _extract_response_text(resp: Any) -> str:
    text = getattr(resp, "text", None)
    if isinstance(text, str):
        return text

    candidates = getattr(resp, "candidates", None) or []
    parts_text: list[str] = []
    for candidate in candidates:
        content = getattr(candidate, "content", None)
        for part in getattr(content, "parts", None) or []:
            part_text = getattr(part, "text", None)
            if isinstance(part_text, str):
                parts_text.append(part_text)
    return "".join(parts_text)


def _extract_usage(resp: Any) -> LLMUsage:
    meta = getattr(resp, "usage_metadata", None)
    if meta is None:
        return LLMUsage()
    prompt_tokens = int(getattr(meta, "prompt_token_count", 0) or 0)
    completion_tokens = int(getattr(meta, "candidates_token_count", 0) or 0)
    total_tokens = int(getattr(meta, "total_token_count", 0) or (prompt_tokens + completion_tokens))
    return LLMUsage(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
    )


def _extract_finish_reason(resp: Any) -> str | None:
    candidates = getattr(resp, "candidates", None) or []
    if not candidates:
        return None
    reason = getattr(candidates[0], "finish_reason", None)
    return str(reason) if reason is not None else None


def _wrap_provider_error(err: Exception) -> LLMProviderError:
    status_code = getattr(err, "code", None) or getattr(err, "status_code", None)
    retryable = status_code in {408, 429, 500, 502, 503, 504} or any(
        term in str(err).lower()
        for term in ("429", "rate limit", "resource exhausted", "timeout", "unavailable")
    )
    return LLMProviderError(
        "google",
        str(err),
        retryable=retryable,
        status_code=status_code if isinstance(status_code, int) else None,
    )


class GoogleLLMProvider:
    """Google Gemini chat completion and streaming adapter via google-genai."""

    def __init__(
        self,
        client: genai.Client | None = None,
        model: str | None = None,
        temperature: float | None = None,
        api_key: str | None = None,
        pricing_calculator: PricingCalculator | None = None,
    ) -> None:
        settings = get_settings()
        effective_key = api_key if api_key is not None else settings.gemini_api_key
        try:
            self.client: genai.Client = client or (
                genai.Client(api_key=effective_key) if effective_key else genai.Client()
            )
        except Exception as err:
            raise LLMProviderError(
                "google",
                f"Failed to initialize Gemini client. Set GEMINI_API_KEY in environment: {err}",
            ) from err

        self.model: str = str(model or settings.chat_model)
        self.temperature: float = float(
            temperature if temperature is not None else settings.llm_temperature
        )
        self.pricing_calculator = pricing_calculator or PricingCalculator()
        self.last_stream_usage: LLMUsage | None = None

    @property
    def provider_name(self) -> str:
        return "google"

    @property
    def default_model(self) -> str:
        return get_settings().chat_model

    def _build_config(
        self,
        *,
        system_instruction: str | None,
        temperature: float | None,
        max_tokens: int | None,
        response_schema: type[BaseModel] | None = None,
    ) -> types.GenerateContentConfig:
        config_kwargs: dict[str, Any] = {
            "temperature": temperature if temperature is not None else self.temperature,
        }
        if system_instruction is not None:
            config_kwargs["system_instruction"] = system_instruction
        if max_tokens is not None:
            config_kwargs["max_output_tokens"] = max_tokens
        if response_schema is not None:
            config_kwargs["response_mime_type"] = "application/json"
            config_kwargs["response_json_schema"] = response_schema.model_json_schema()
        return types.GenerateContentConfig(**config_kwargs)

    async def complete(
        self,
        messages: list[ChatMessage],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        response_schema: type[BaseModel] | None = None,
    ) -> LLMResponse:
        contents, system_instruction = _build_contents_and_system(messages)
        target_model = str(model or self.model)
        config = self._build_config(
            system_instruction=system_instruction,
            temperature=temperature,
            max_tokens=max_tokens,
            response_schema=response_schema,
        )

        start = time.perf_counter()
        try:
            resp = await self.client.aio.models.generate_content(
                model=target_model,
                contents=contents,
                config=config,
            )
        except Exception as err:
            raise _wrap_provider_error(err) from err

        raw_text = _extract_response_text(resp)
        parsed_obj: Any = None
        if response_schema is not None:
            try:
                parsed_obj = response_schema.model_validate_json(raw_text)
            except (ValidationError, ValueError) as err:
                raise LLMValidationError(
                    f"Structured output validation failed for {response_schema.__name__}: {err}"
                ) from err

        usage = _extract_usage(resp)
        usage.cost_usd = self.pricing_calculator.calculate_cost(
            target_model,
            usage.prompt_tokens,
            usage.completion_tokens,
        )

        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        return LLMResponse(
            content=raw_text,
            model=target_model,
            provider=self.provider_name,
            usage=usage,
            latency_ms=latency_ms,
            finish_reason=_extract_finish_reason(resp),
            parsed=parsed_obj,
        )

    async def stream(
        self,
        messages: list[ChatMessage],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> AsyncIterator[str]:
        contents, system_instruction = _build_contents_and_system(messages)
        target_model = str(model or self.model)
        config = self._build_config(
            system_instruction=system_instruction,
            temperature=temperature,
            max_tokens=max_tokens,
        )

        self.last_stream_usage = None
        last_chunk_usage: LLMUsage | None = None
        try:
            stream_obj = self.client.aio.models.generate_content_stream(
                model=target_model,
                contents=contents,
                config=config,
            )
            if inspect.isawaitable(stream_obj):
                stream_iter = await stream_obj
            else:
                stream_iter = stream_obj

            async for chunk in stream_iter:
                if getattr(chunk, "usage_metadata", None) is not None:
                    last_chunk_usage = _extract_usage(chunk)
                text = _extract_response_text(chunk)
                if text:
                    yield text

            if last_chunk_usage is not None:
                last_chunk_usage.cost_usd = self.pricing_calculator.calculate_cost(
                    target_model,
                    last_chunk_usage.prompt_tokens,
                    last_chunk_usage.completion_tokens,
                )
                self.last_stream_usage = last_chunk_usage
        except LLMProviderError:
            raise
        except Exception as err:
            raise _wrap_provider_error(err) from err


__all__ = ["GoogleLLMProvider"]
