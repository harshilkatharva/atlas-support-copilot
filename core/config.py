"""Centralized configuration loaded from environment variables and `.env`."""

from __future__ import annotations

import math
from datetime import date
from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings for the Atlas Support Copilot."""

    # --- Model Gateway & Providers ---
    llm_provider: str = "gemini"
    chat_model: str = "gemini-3.5-flash-lite"
    judge_model: str = "gemini-3.1-flash-lite"
    embedding_model: str = "gemini-embedding-001"
    embedding_dimensions: int = 768
    gemini_api_key: str | None = None

    fallback_provider: str = "ollama"
    fallback_base_url: str = "http://ollama:11434/v1"
    fallback_model: str = "qwen2.5:3b"

    # --- Reranker & Retrieval ---
    reranker_provider: str = "local"
    reranker_model: str = "cross-encoder/ms-marco-MiniLM-L-6-v2"
    reranker_batch_size: int = 16
    retrieval_timeout_seconds: float = 10.0
    enable_reranking: bool = True

    # --- Ingestion ---
    ingest_chunk_size: int = 450
    ingest_chunk_overlap: int = 60
    ingest_embedding_batch_size: int = 32
    ingest_kb_root: str = "kb"
    ingest_admin_api_key: str | None = None

    # --- Embedding Resilience & Cache ---
    embedding_max_retries: int = 3
    embedding_initial_backoff: float = 0.5
    embedding_max_backoff: float = 10.0
    embedding_timeout_seconds: float = 30.0
    embedding_cache_size: int = 512

    # --- LLM & RAG ---
    llm_timeout_seconds: float = 30.0
    llm_max_retries: int = 3
    llm_temperature: float = 0.2
    rag_min_relevance_score: float = 0.0

    # --- Agent Caps & MCP Tools ---
    max_agent_steps: int = 6
    max_tokens_per_request: int = 12000
    max_wall_clock_seconds: float = 30.0
    max_reflection_revisions: int = 2
    mcp_timeout_seconds: float = 10.0
    mcp_max_retries: int = 2
    mcp_initial_backoff: float = 0.25
    mcp_max_backoff: float = 5.0

    # --- Session Memory Bounds & Prompts ---
    session_max_messages: int = 20
    session_max_tokens: int = 5000
    session_compact_ratio: float = 0.5
    session_summary_max_tokens: int = 600
    prompt_version: str = "v1"
    reference_utc_date: str | None = None

    @field_validator("reference_utc_date", mode="before")
    @classmethod
    def _validate_reference_utc_date(cls, value: object) -> str | None:
        if value is None:
            return None
        clean = str(value).strip()
        if not clean:
            return None
        date.fromisoformat(clean)
        return clean

    # --- Guardrails, Reliability, Budgets & Observability ---
    max_input_chars: int = 4000
    circuit_breaker_failure_threshold: int = 3
    circuit_breaker_recovery_seconds: float = 30.0
    max_request_budget_usd: float = 0.05
    tenant_daily_budget_usd: float = 2.00
    daily_spend_cap_usd: float = 5.00
    project_spend_hard_cap_usd: float | None = None
    tenant_rpm_limit: int = 60

    @field_validator("project_spend_hard_cap_usd", mode="before")
    @classmethod
    def _validate_project_spend_hard_cap_usd(cls, value: object) -> float | None:
        if value is None:
            return None
        if isinstance(value, bool):
            raise ValueError("project_spend_hard_cap_usd cannot be a boolean")
        if isinstance(value, str):
            clean = value.strip()
            if not clean or clean.lower() in {"none", "null"}:
                return None
            parsed = float(clean)
        elif isinstance(value, (int, float)):
            parsed = float(value)
        else:
            raise ValueError("project_spend_hard_cap_usd must be a number or null")
        if not math.isfinite(parsed) or parsed < 0:
            raise ValueError("project_spend_hard_cap_usd must be finite and >= 0")
        return parsed

    tenant_burst_limit: int = 10
    trace_export_path: str | None = None

    # --- Infrastructure & Multi-Tenancy ---
    log_level: str = "INFO"
    database_url: str = "postgresql+psycopg://atlas:atlas@postgres:5432/atlas"
    database_admin_url: str | None = None
    mock_api_url: str = "http://mock_api:8001"
    registered_tenants: list[str] = Field(
        default_factory=lambda: ["acme", "globex", "initech", "soylent"]
    )
    tenant_api_keys: dict[str, str] = Field(default_factory=dict)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    @staticmethod
    def _to_psycopg_dsn(dsn: str) -> str:
        if dsn.startswith("postgresql+psycopg://"):
            return "postgresql://" + dsn.removeprefix("postgresql+psycopg://")
        return dsn

    def psycopg_dsn(self) -> str:
        """Return a psycopg3-compatible PostgreSQL connection URI for runtime queries."""
        return self._to_psycopg_dsn(self.database_url)

    def admin_psycopg_dsn(self) -> str:
        """Return psycopg3-compatible PostgreSQL URI for privileged DDL/schema init."""
        return self._to_psycopg_dsn(self.database_admin_url or self.database_url)


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()


def reset_settings() -> None:
    """Clear the cached settings instance to reload updated environment variables."""
    get_settings.cache_clear()


__all__ = [
    "Settings",
    "get_settings",
    "reset_settings",
]
