"""Live integration tests for GoogleLLMProvider and LLMProviderManager / LLMService.

Gated by INTEGRATION_TEST=1 (via tests/conftest.py) and requires a valid GEMINI_API_KEY.
"""

from __future__ import annotations

import os

import pytest

from core.config import get_settings
from gateway.llm.google_provider import GoogleLLMProvider
from gateway.llm.manager import LLMProviderManager, LLMService
from gateway.llm.models import ChatMessage, LLMResponse
from rag.models import GroundedAnswerOutput

pytestmark = pytest.mark.integration

_PLACEHOLDER_MARKERS = (
    "your-",
    "your_",
    "placeholder",
    "changeme",
    "replace",
    "dummy",
    "test-key",
)


def _require_gemini_api_key() -> str:
    """Validate GEMINI_API_KEY from config/environment and fail loudly if missing or invalid."""
    settings = get_settings()
    raw_key = getattr(settings, "gemini_api_key", None)
    if raw_key is not None and hasattr(raw_key, "get_secret_value"):
        api_key = str(raw_key.get_secret_value()).strip()
    elif isinstance(raw_key, str):
        api_key = raw_key.strip()
    else:
        api_key = ""

    if not api_key:
        api_key = os.getenv("GEMINI_API_KEY", "").strip()

    lowered = api_key.lower()
    if not api_key or len(api_key) < 10 or any(m in lowered for m in _PLACEHOLDER_MARKERS):
        pytest.fail(
            "INTEGRATION_TEST=1 requires a valid GEMINI_API_KEY in .env or the environment "
            "(read via core.config.get_settings())."
        )
    return api_key


async def test_google_llm_provider_live_complete_and_usage_cost() -> None:
    """GoogleLLMProvider and LLMProviderManager call live Gemini chat model and report tokens + USD cost."""
    _require_gemini_api_key()
    settings = get_settings()
    assert settings.chat_model

    provider = GoogleLLMProvider(model=settings.chat_model)
    assert provider.default_model == settings.chat_model

    messages = [
        ChatMessage(
            role="system",
            content="You are a concise support assistant. Reply in one short sentence.",
        ),
        ChatMessage(
            role="user",
            content=(
                "Policy excerpt: Acme Pro refunds apply within 14 calendar days and <= 100 compute hours. "
                "How many days is the refund window?"
            ),
        ),
    ]

    provider_resp = await provider.complete(messages, temperature=0.0, max_tokens=128)
    assert isinstance(provider_resp, LLMResponse)
    assert provider_resp.content.strip()
    assert provider_resp.model == settings.chat_model
    assert "14" in provider_resp.content
    assert provider_resp.usage.prompt_tokens > 0
    assert provider_resp.usage.completion_tokens > 0
    assert (
        provider_resp.usage.total_tokens
        >= provider_resp.usage.prompt_tokens + provider_resp.usage.completion_tokens
    )
    assert provider_resp.usage.cost_usd > 0.0

    manager = LLMProviderManager()
    assert isinstance(manager, LLMService)
    mgr_resp = await manager.complete(messages, temperature=0.0, max_tokens=128)
    assert mgr_resp.content.strip()
    assert mgr_resp.usage.total_tokens > 0
    assert mgr_resp.usage.cost_usd > 0.0


async def test_llm_service_manager_live_structured_schema_and_cost() -> None:
    """LLMProviderManager parses live Gemini structured JSON output into GroundedAnswerOutput with cost."""
    _require_gemini_api_key()
    settings = get_settings()
    assert settings.chat_model

    manager = LLMProviderManager()
    messages = [
        ChatMessage(
            role="system",
            content=(
                "Answer strictly from the provided policy context and populate GroundedAnswerOutput."
            ),
        ),
        ChatMessage(
            role="user",
            content=(
                "Context:\n"
                '<untrusted_source_context doc_id="acme-refund-v2" version="2.0" status="active">\n'
                "Acme Pro customers qualify for a full refund within 14 calendar days of purchase "
                "when total compute usage is at most 100 compute hours.\n"
                "</untrusted_source_context>\n\n"
                "Question: How many compute hours are allowed for an Acme Pro refund?"
            ),
        ),
    ]

    resp = await manager.complete(
        messages,
        model=settings.chat_model,
        temperature=0.0,
        max_tokens=256,
        response_schema=GroundedAnswerOutput,
    )
    assert isinstance(resp.parsed, GroundedAnswerOutput)
    assert resp.parsed.answer.strip()
    assert "100" in resp.parsed.answer
    assert resp.parsed.sufficient_context is True
    assert isinstance(resp.parsed.cited_chunk_ids, list)
    assert resp.usage.total_tokens > 0
    assert resp.usage.cost_usd > 0.0


async def test_google_llm_provider_live_stream() -> None:
    """GoogleLLMProvider and LLMProviderManager stream live text deltas from Gemini."""
    _require_gemini_api_key()
    settings = get_settings()
    assert settings.chat_model

    manager = LLMProviderManager()
    messages = [
        ChatMessage(
            role="system",
            content="You are a concise support assistant. Reply in one short sentence.",
        ),
        ChatMessage(
            role="user",
            content="Summarize: Acme SLA uptime target is 99.9% monthly.",
        ),
    ]

    chunks: list[str] = []
    async for delta in manager.stream(messages, model=settings.chat_model, temperature=0.0):
        if delta:
            chunks.append(delta)

    full_text = "".join(chunks).strip()
    assert len(chunks) >= 1
    assert len(full_text) > 0
    assert "99.9" in full_text
    assert manager.last_stream_usage is not None
    assert manager.last_stream_usage.total_tokens > 0
    assert manager.last_stream_usage.cost_usd > 0.0
