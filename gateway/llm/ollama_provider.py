"""Local Ollama OpenAI-compatible HTTP adapter for fallback chat completion and streaming."""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
from typing import Any

import httpx
from pydantic import BaseModel, ValidationError

from core.config import get_settings
from gateway.exceptions import LLMProviderError, LLMValidationError
from gateway.pricing import PricingCalculator

from .models import ChatMessage, LLMResponse, LLMUsage, format_chat_message_content

_RETRYABLE_HTTP_STATUS = frozenset({408, 429, 500, 502, 503, 504})


class OllamaLLMProvider:
    """Async OpenAI-compatible HTTP client targeting a local Ollama endpoint."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        model: str | None = None,
        temperature: float | None = None,
        timeout_seconds: float | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        pricing_calculator: PricingCalculator | None = None,
    ) -> None:
        settings = get_settings()
        self.base_url = (base_url or settings.fallback_base_url).rstrip("/")
        self.model = str(model or settings.fallback_model)
        self.temperature = float(
            temperature if temperature is not None else settings.llm_temperature
        )
        self.timeout_seconds = float(
            timeout_seconds if timeout_seconds is not None else settings.llm_timeout_seconds
        )
        self._transport = transport
        self.pricing_calculator = pricing_calculator or PricingCalculator()
        self.last_stream_usage: LLMUsage | None = None

    @property
    def provider_name(self) -> str:
        return "ollama"

    @property
    def default_model(self) -> str:
        return get_settings().fallback_model

    def _build_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.base_url,
            timeout=self.timeout_seconds,
            transport=self._transport,
        )

    def _build_payload(
        self,
        messages: list[ChatMessage],
        *,
        model: str | None,
        temperature: float | None,
        max_tokens: int | None,
        stream: bool,
        response_schema: type[BaseModel] | None = None,
    ) -> tuple[str, dict[str, Any]]:
        target_model = str(model or self.model)
        serialized_msgs: list[dict[str, str]] = [
            {"role": m.role, "content": format_chat_message_content(m)} for m in messages
        ]
        if response_schema is not None:
            schema_json = json.dumps(response_schema.model_json_schema())
            field_hints = ", ".join(response_schema.model_fields.keys())
            serialized_msgs = [
                {
                    "role": "system",
                    "content": (
                        f"Return ONLY a single flat JSON data object with top-level keys [{field_hints}] "
                        f"matching this schema (never wrap fields inside 'properties' or repeat schema "
                        f"metadata like 'title'/'type'/'required'): {schema_json}"
                    ),
                },
                *serialized_msgs,
            ]

        payload: dict[str, Any] = {
            "model": target_model,
            "messages": serialized_msgs,
            "temperature": temperature if temperature is not None else self.temperature,
            "stream": stream,
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if response_schema is not None:
            payload["response_format"] = {"type": "json_object"}
        return target_model, payload

    @staticmethod
    def _extract_content(data: dict[str, Any]) -> str:
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            return ""
        first = choices[0]
        if not isinstance(first, dict):
            return ""
        msg = first.get("message")
        if isinstance(msg, dict) and msg.get("content") is not None:
            return str(msg["content"])
        return str(first.get("text") or "")

    @staticmethod
    def _parse_structured_content(
        raw_text: str,
        response_schema: type[BaseModel],
    ) -> tuple[BaseModel, str]:
        cleaned = raw_text.strip()
        if cleaned.startswith("```"):
            lines = cleaned.splitlines()
            if len(lines) >= 2 and lines[-1].strip().startswith("```"):
                cleaned = "\n".join(lines[1:-1]).strip()

        try:
            return response_schema.model_validate_json(cleaned), raw_text
        except (ValidationError, ValueError) as first_err:
            try:
                decoded = json.loads(cleaned)
            except (json.JSONDecodeError, ValueError) as json_err:
                raise LLMValidationError(
                    f"Ollama structured output validation failed for {response_schema.__name__}: {first_err}"
                ) from json_err

            if isinstance(decoded, dict):
                for wrapper_key in ("properties", "data", response_schema.__name__):
                    wrapped = decoded.get(wrapper_key)
                    if isinstance(wrapped, dict):
                        try:
                            parsed = response_schema.model_validate(wrapped)
                            return parsed, parsed.model_dump_json()
                        except (ValidationError, ValueError):
                            pass

            raise LLMValidationError(
                f"Ollama structured output validation failed for {response_schema.__name__}: {first_err}"
            ) from first_err

    def _extract_usage(self, data: dict[str, Any], target_model: str) -> LLMUsage:
        raw_usage = data.get("usage")
        if not isinstance(raw_usage, dict):
            return LLMUsage()
        prompt_tokens = int(raw_usage.get("prompt_tokens") or 0)
        completion_tokens = int(raw_usage.get("completion_tokens") or 0)
        total_tokens = int(raw_usage.get("total_tokens") or (prompt_tokens + completion_tokens))
        cost_usd = self.pricing_calculator.calculate_cost(
            target_model,
            prompt_tokens,
            completion_tokens,
        )
        return LLMUsage(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            cost_usd=cost_usd,
        )

    async def complete(
        self,
        messages: list[ChatMessage],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        response_schema: type[BaseModel] | None = None,
    ) -> LLMResponse:
        target_model, payload = self._build_payload(
            messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            stream=False,
            response_schema=response_schema,
        )
        start = time.perf_counter()
        try:
            async with self._build_client() as client:
                response = await client.post("/chat/completions", json=payload)
        except httpx.HTTPError as err:
            raise LLMProviderError("ollama", str(err), retryable=True) from err

        if response.status_code >= 400:
            raise LLMProviderError(
                "ollama",
                f"Ollama returned HTTP {response.status_code}: {response.text}",
                retryable=response.status_code in _RETRYABLE_HTTP_STATUS,
                status_code=response.status_code,
            )

        data = response.json()
        raw_text = self._extract_content(data if isinstance(data, dict) else {})
        parsed_obj: Any = None
        if response_schema is not None:
            parsed_obj, raw_text = self._parse_structured_content(raw_text, response_schema)

        usage = self._extract_usage(data if isinstance(data, dict) else {}, target_model)
        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        return LLMResponse(
            content=raw_text,
            model=target_model,
            provider=self.provider_name,
            usage=usage,
            latency_ms=latency_ms,
            finish_reason="stop",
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
        target_model, payload = self._build_payload(
            messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            stream=True,
        )
        self.last_stream_usage = None
        try:
            async with (
                self._build_client() as client,
                client.stream("POST", "/chat/completions", json=payload) as response,
            ):
                if response.status_code >= 400:
                    body = await response.aread()
                    raise LLMProviderError(
                        "ollama",
                        f"Ollama stream returned HTTP {response.status_code}: "
                        f"{body.decode('utf-8', errors='replace')}",
                        retryable=response.status_code in _RETRYABLE_HTTP_STATUS,
                        status_code=response.status_code,
                    )

                async for line in response.aiter_lines():
                    clean = line.strip()
                    if not clean or not clean.startswith("data:"):
                        continue
                    data_str = clean.removeprefix("data:").strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data_str)
                    except ValueError:
                        continue
                    if isinstance(chunk, dict):
                        if isinstance(chunk.get("usage"), dict):
                            self.last_stream_usage = self._extract_usage(chunk, target_model)
                        choices = chunk.get("choices")
                        if isinstance(choices, list) and choices:
                            delta = (
                                choices[0].get("delta") if isinstance(choices[0], dict) else None
                            )
                            if isinstance(delta, dict) and delta.get("content"):
                                yield str(delta["content"])
        except httpx.HTTPError as err:
            raise LLMProviderError("ollama", str(err), retryable=True) from err


__all__ = ["OllamaLLMProvider"]
