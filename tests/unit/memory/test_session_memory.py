"""Blind specification tests for memory (C4 session isolation & C6 bounded compaction)."""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator, Mapping, Sequence
from datetime import UTC, datetime
from types import TracebackType
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from core.config import get_settings
from gateway.exceptions import AtlasError, TenantIsolationError
from gateway.llm.manager import LLMProviderManager
from gateway.llm.models import ChatMessage, LLMResponse, LLMUsage
from memory.in_memory_store import InMemorySessionStore
from memory.manager import SessionMemoryManager
from memory.models import MemoryMessage, SessionState
from memory.postgres_store import SESSION_SCHEMA_SQL, PostgresSessionStore
from memory.token_counter import (
    HeuristicTokenCounter,
    TiktokenCounter,
    get_default_token_counter,
)


class _DummyRecordingProvider:
    """Minimal LLMProvider stub used to satisfy LLMProviderManager construction."""

    @property
    def provider_name(self) -> str:
        return "fake"

    @property
    def default_model(self) -> str:
        return "fake-flash-lite"

    async def complete(
        self,
        messages: list[ChatMessage],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        response_schema: type[BaseModel] | None = None,
    ) -> LLMResponse:
        del messages, model, temperature, max_tokens, response_schema
        return LLMResponse(
            content="",
            model="fake-flash-lite",
            provider="fake",
            usage=LLMUsage(prompt_tokens=0, completion_tokens=0, total_tokens=0),
            latency_ms=0.0,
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
        if False:
            yield ""


class _RecordingLLMService(LLMProviderManager):
    """Fake LLMService recording summarization calls and optionally failing or returning verbose output."""

    def __init__(self, *, fail: bool = False, verbose_tokens: int = 0) -> None:
        super().__init__(provider=_DummyRecordingProvider())
        self.fail = fail
        self.verbose_tokens = verbose_tokens
        self.calls: list[list[ChatMessage]] = []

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
        del provider, model, temperature, max_tokens, response_schema
        self.calls.append(list(messages))
        if self.fail:
            raise RuntimeError("Simulated LLM outage during session summarization")
        call_num = len(self.calls)
        if self.verbose_tokens > 0:
            content = " ".join(f"summaryword{i}" for i in range(self.verbose_tokens))
        else:
            content = (
                f"Compacted summary #{call_num}: customer discussed refund window and order checks."
            )
        return LLMResponse(
            content=content,
            model="fake-flash-lite",
            provider="fake",
            usage=LLMUsage(prompt_tokens=30, completion_tokens=15, total_tokens=45),
            latency_ms=2.0,
        )


def _count_with(counter: Any, text: str) -> int:
    for method_name in ("count_tokens", "count", "count_text"):
        fn = getattr(counter, method_name, None)
        if callable(fn):
            return int(fn(text))
    if callable(counter):
        return int(counter(text))
    raise AssertionError(f"Token counter {type(counter)!r} exposes no recognized count method")


def test_token_counters_measure_empty_short_and_long_text() -> None:
    """TiktokenCounter, HeuristicTokenCounter, and get_default_token_counter count tokens monotonically."""
    default_counter = get_default_token_counter()
    assert default_counter is not None

    for counter in (TiktokenCounter(), HeuristicTokenCounter(), default_counter):
        assert _count_with(counter, "") == 0
        short_count = _count_with(counter, "Acme refund policy")
        long_count = _count_with(
            counter,
            "Acme active refund policy allows refunds within 14 calendar days and at most 100 compute hours.",
        )
        assert short_count > 0
        assert long_count > short_count


def test_settings_memory_compaction_and_prompt_defaults() -> None:
    """Settings exposes dynamic compaction ratio, summary budget, and prompt_version defaults."""
    settings = get_settings()
    assert settings.session_compact_ratio == 0.5
    assert settings.session_summary_max_tokens == 600
    assert settings.prompt_version == "v1"


def test_session_schema_sql_defines_tables_and_rls() -> None:
    """SESSION_SCHEMA_SQL defines chat_sessions, chat_messages, pinned, summary_tokens, and RLS policies."""
    upper = SESSION_SCHEMA_SQL.upper()
    assert "CHAT_SESSIONS" in upper
    assert "CHAT_MESSAGES" in upper
    assert "TENANT_ID" in upper
    assert "PINNED" in upper
    assert "SUMMARY_TOKENS" in upper
    assert "ROW LEVEL SECURITY" in upper
    assert "CREATE POLICY" in upper


def test_memory_models_and_pin_validation() -> None:
    """MemoryMessage and SessionState validate pinned rules (system cannot be pinned) and summary_tokens."""
    msg = MemoryMessage(
        id="msg-1",
        tenant_id="acme",
        session_id="sess-1",
        role="user",
        content="Check ORD-1042",
        token_count=4,
        created_at=datetime.now(UTC),
        metadata={"source": "chat"},
        pinned=True,
    )
    assert msg.pinned is True

    assistant_pinned = MemoryMessage(
        id="msg-2",
        tenant_id="acme",
        session_id="sess-1",
        role="assistant",
        content="Approved refund #R-9",
        token_count=5,
        created_at=datetime.now(UTC),
        pinned=True,
    )
    assert assistant_pinned.pinned is True

    with pytest.raises(ValidationError):
        MemoryMessage(
            id="msg-sys",
            tenant_id="acme",
            session_id="sess-1",
            role="system",
            content="System prompt",
            token_count=3,
            created_at=datetime.now(UTC),
            pinned=True,
        )

    state = SessionState(
        tenant_id="acme",
        session_id="sess-1",
        summary="",
        summary_tokens=0,
        messages=[msg],
        total_tokens=4,
        compacted_count=0,
    )
    assert state.tenant_id == "acme"
    assert state.summary_tokens == 0
    assert state.messages[0].content == "Check ORD-1042"


@pytest.mark.parametrize("bad_value", ["", "   ", "\t\n"])
async def test_session_memory_manager_rejects_blank_tenant_or_session(bad_value: str) -> None:
    """Blank tenant_id or session_id fails closed with TenantIsolationError / validation error."""
    manager = SessionMemoryManager(store=InMemorySessionStore())

    with pytest.raises((TenantIsolationError, AtlasError, ValueError)):
        await manager.get_context(bad_value, "sess-1")

    with pytest.raises((TenantIsolationError, AtlasError, ValueError)):
        await manager.get_context("acme", bad_value)

    with pytest.raises((TenantIsolationError, AtlasError, ValueError)):
        await manager.add_turn(
            bad_value,
            "sess-1",
            user_query="Hello",
            assistant_answer="Hi",
        )

    with pytest.raises((TenantIsolationError, AtlasError, ValueError)):
        await manager.add_turn(
            "acme",
            bad_value,
            user_query="Hello",
            assistant_answer="Hi",
        )


async def test_session_memory_isolates_identical_session_ids_across_tenants() -> None:
    """Identical session_id under two tenants never leaks messages or summaries across tenants."""
    manager = SessionMemoryManager(store=InMemorySessionStore())

    await manager.add_turn(
        "acme",
        "shared-sess-id",
        user_query="Acme secret token ACME-SECRET-99",
        assistant_answer="Acme refund window is 14 days.",
    )
    await manager.add_turn(
        "globex",
        "shared-sess-id",
        user_query="Globex GPU NCCL issue",
        assistant_answer="Check InfiniBand RDMA link.",
    )

    acme_ctx = await manager.get_context("acme", "shared-sess-id")
    globex_ctx = await manager.get_context("globex", "shared-sess-id")

    assert len(acme_ctx.messages) == 2
    assert all("ACME-SECRET-99" in m.content or "Acme" in m.content for m in acme_ctx.messages)
    assert len(globex_ctx.messages) == 2
    assert all("ACME-SECRET-99" not in m.content for m in globex_ctx.messages)


async def test_session_memory_compaction_triggered_by_message_cap_20() -> None:
    """Exceeding 20 messages triggers compaction of oldest half into LLM summary."""
    llm = _RecordingLLMService()
    manager = SessionMemoryManager(store=InMemorySessionStore(), llm_service=llm)

    # 10 turns = 20 messages (at limit, not over) -> no compaction yet.
    for idx in range(1, 11):
        state = await manager.add_turn(
            "acme",
            "msg-cap-sess",
            user_query=f"User question {idx}",
            assistant_answer=f"Assistant answer {idx}",
        )

    assert len(state.messages) == 20
    assert state.compacted_count == 0
    assert not state.summary
    assert len(llm.calls) == 0

    # 11th turn = 22 messages > 20 -> triggers compaction of oldest half.
    compacted_state = await manager.add_turn(
        "acme",
        "msg-cap-sess",
        user_query="User question 11",
        assistant_answer="Assistant answer 11",
    )

    assert len(llm.calls) == 1
    assert compacted_state.compacted_count > 0
    assert "Compacted summary #1" in compacted_state.summary
    assert len(compacted_state.messages) <= 20
    assert len(compacted_state.messages) < 22
    contents = [m.content for m in compacted_state.messages]
    assert "User question 11" in contents
    assert "Assistant answer 11" in contents
    assert "User question 1" not in contents


async def test_session_memory_compaction_triggered_by_token_cap_5000() -> None:
    """Exceeding 5,000 tokens triggers compaction of ~2,500 oldest tokens even below 20 messages."""
    llm = _RecordingLLMService()
    counter = TiktokenCounter()
    manager = SessionMemoryManager(
        store=InMemorySessionStore(),
        llm_service=llm,
        token_counter=counter,
    )

    # Each turn is ~1,360 tokens (~680 user + ~680 assistant). 3 turns = ~4,080 tokens (under 5,000).
    for idx in range(1, 4):
        user_text = f"turn_{idx}_question " + " ".join(f"policyword{i}" for i in range(225))
        assistant_text = f"turn_{idx}_answer " + " ".join(f"evidenceword{i}" for i in range(225))
        state = await manager.add_turn(
            "acme",
            "tok-cap-sess",
            user_query=user_text,
            assistant_answer=assistant_text,
        )

    assert len(state.messages) == 6
    assert state.total_tokens <= 5000
    assert state.compacted_count == 0
    assert len(llm.calls) == 0

    # 4th turn pushes total_tokens > 5,000 while message count is only 8 (well below 20).
    fourth_user = "turn_4_question " + " ".join(f"finalquery{i}" for i in range(225))
    fourth_assistant = "turn_4_answer " + " ".join(f"finalanswer{i}" for i in range(225))
    after_fourth = await manager.add_turn(
        "acme",
        "tok-cap-sess",
        user_query=fourth_user,
        assistant_answer=fourth_assistant,
    )

    assert len(llm.calls) == 1
    assert after_fourth.compacted_count > 0
    assert after_fourth.total_tokens <= 5000
    assert "Compacted summary #1" in after_fourth.summary
    assert any("turn_4_question" in m.content for m in after_fourth.messages)
    assert not any("turn_1_question" in m.content for m in after_fourth.messages)

    # Pushing past 5,000 tokens again updates/rolls the summary cleanly.
    for idx in (5, 6):
        after_more = await manager.add_turn(
            "acme",
            "tok-cap-sess",
            user_query=f"turn_{idx}_question " + " ".join(f"rollq{i}" for i in range(350)),
            assistant_answer=f"turn_{idx}_answer " + " ".join(f"rolla{i}" for i in range(350)),
        )
    assert len(llm.calls) >= 2
    assert after_more.total_tokens <= 5000
    assert "Compacted summary #" in after_more.summary


async def test_session_memory_selective_pinning_and_summary_token_budget() -> None:
    """Compaction never drops pinned user/assistant messages and enforces summary_max_tokens in total_tokens."""
    llm = _RecordingLLMService()
    manager = SessionMemoryManager(
        store=InMemorySessionStore(),
        llm_service=llm,
        compact_ratio=0.5,
        summary_max_tokens=600,
    )

    # Turn 1: pinned user constraint.
    await manager.add_turn(
        "acme",
        "pin-sess",
        user_query="PINNED GOAL: Refund for ORD-1042 must stay under 100 compute hours.",
        assistant_answer="Unpinned ack 1.",
        user_pinned=True,
        assistant_pinned=False,
    )
    # Turns 2..4: unpinned turns.
    for idx in range(2, 5):
        await manager.add_turn(
            "acme",
            "pin-sess",
            user_query=f"Unpinned user {idx}",
            assistant_answer=f"Unpinned assistant {idx}",
        )
    # Turn 5: pinned assistant approval decision.
    await manager.add_turn(
        "acme",
        "pin-sess",
        user_query="Unpinned user 5",
        assistant_answer="PINNED APPROVAL: Refund approved for $299.00.",
        user_pinned=False,
        assistant_pinned=True,
    )
    # Turns 6..12: push total messages > 20 to trigger 50% unpinned compaction.
    for idx in range(6, 13):
        state = await manager.add_turn(
            "acme",
            "pin-sess",
            user_query=f"Unpinned user {idx}",
            assistant_answer=f"Unpinned assistant {idx}",
        )

    assert state.compacted_count > 0
    assert state.summary_tokens > 0
    assert state.summary_tokens <= 600
    expected_total = sum(m.token_count for m in state.messages) + state.summary_tokens
    assert state.total_tokens == expected_total

    pinned_contents = [m.content for m in state.messages if m.pinned]
    assert pinned_contents == [
        "PINNED GOAL: Refund for ORD-1042 must stay under 100 compute hours.",
        "PINNED APPROVAL: Refund approved for $299.00.",
    ]
    # Unpinned early turn 2 should have been compacted away while turn 12 stays.
    all_contents = [m.content for m in state.messages]
    assert "Unpinned user 2" not in all_contents
    assert "Unpinned user 12" in all_contents

    # Over-budget LLM summary output is capped at summary_max_tokens.
    verbose_llm = _RecordingLLMService(verbose_tokens=400)
    capped_manager = SessionMemoryManager(
        store=InMemorySessionStore(),
        llm_service=verbose_llm,
        max_messages=4,
        max_tokens=5000,
        compact_ratio=0.5,
        summary_max_tokens=100,
    )
    for idx in range(1, 4):
        capped_state = await capped_manager.add_turn(
            "acme",
            "cap-summary-sess",
            user_query=f"Query {idx}",
            assistant_answer=f"Answer {idx}",
        )
    assert capped_state.compacted_count > 0
    assert 0 < capped_state.summary_tokens <= 100
    assert (
        capped_state.total_tokens
        == sum(m.token_count for m in capped_state.messages) + capped_state.summary_tokens
    )


async def test_session_memory_compaction_fallback_when_llm_none_or_failing() -> None:
    """Compaction degrades safely with a deterministic fallback summary if LLM is None or errors."""
    no_llm_manager = SessionMemoryManager(
        store=InMemorySessionStore(),
        llm_service=None,
        max_messages=4,
        max_tokens=5000,
        compact_ratio=0.5,
        summary_max_tokens=600,
    )
    for idx in range(1, 4):
        state_none = await no_llm_manager.add_turn(
            "acme",
            "fallback-none",
            user_query=f"Query {idx}",
            assistant_answer=f"Answer {idx}",
        )
    assert state_none.compacted_count > 0
    assert len(state_none.messages) <= 4
    assert bool(state_none.summary.strip())
    assert 0 < state_none.summary_tokens <= 600

    failing_llm = _RecordingLLMService(fail=True)
    failing_manager = SessionMemoryManager(
        store=InMemorySessionStore(),
        llm_service=failing_llm,
        max_messages=4,
        max_tokens=5000,
        compact_ratio=0.5,
        summary_max_tokens=600,
    )
    for idx in range(1, 4):
        state_err = await failing_manager.add_turn(
            "acme",
            "fallback-err",
            user_query=f"Err query {idx}",
            assistant_answer=f"Err answer {idx}",
        )
    assert len(failing_llm.calls) >= 1
    assert state_err.compacted_count > 0
    assert len(state_err.messages) <= 4
    assert bool(state_err.summary.strip())


class _SessionSQLInspectingFakeCursor:
    """Fake async cursor enforcing tenant_id filtering ONLY when SQL WHERE filters tenant_id."""

    def __init__(
        self,
        sessions: list[dict[str, Any]],
        messages: list[dict[str, Any]],
        executed: list[tuple[str, Any]],
        *,
        row_factory: Any = None,
    ) -> None:
        self._sessions = sessions
        self._messages = messages
        self._executed = executed
        self._row_factory = row_factory
        self._last_results: list[Any] = []

    async def __aenter__(self) -> _SessionSQLInspectingFakeCursor:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        del exc_type, exc, tb

    async def execute(self, sql: str, params: Any = None) -> None:
        normalized = " ".join(sql.split())
        self._executed.append((normalized, params))
        upper = normalized.upper()

        if "SELECT" not in upper:
            self._last_results = []
            return

        where_match = re.search(
            r"\bWHERE\b(.*?)(?:\bORDER\s+BY\b|\bLIMIT\b|$)",
            normalized,
            flags=re.IGNORECASE,
        )
        where_clause = where_match.group(1) if where_match else ""
        has_tenant_filter = bool(re.search(r"\btenant_id\s*=", where_clause, flags=re.IGNORECASE))

        tenant_val: str | None = None
        session_val: str | None = None
        if isinstance(params, Mapping):
            tenant_val = str(params["tenant_id"]) if "tenant_id" in params else None
            session_val = str(params["session_id"]) if "session_id" in params else None
        elif isinstance(params, Sequence) and not isinstance(params, str | bytes):
            str_params = [p for p in params if isinstance(p, str)]
            for val in str_params:
                if val in {"acme", "globex", "initech", "soylent"} and has_tenant_filter:
                    tenant_val = val
                elif session_val is None:
                    session_val = val

        if "CHAT_SESSIONS" in upper:
            rows = list(self._sessions)
        elif "CHAT_MESSAGES" in upper:
            rows = list(self._messages)
        else:
            self._last_results = []
            return

        if session_val is not None:
            rows = [r for r in rows if r["session_id"] == session_val]
        if has_tenant_filter and tenant_val is not None:
            rows = [r for r in rows if r["tenant_id"] == tenant_val]

        select_match = re.search(r"\bSELECT\b(.*?)\bFROM\b", normalized, flags=re.IGNORECASE)
        cols: list[str] = []
        if select_match:
            for expr in select_match.group(1).split(","):
                alias = re.search(r"\bAS\s+([A-Za-z_][A-Za-z0-9_]*)\s*$", expr.strip(), re.I)
                if alias:
                    cols.append(alias.group(1))
                else:
                    cols.append(expr.strip().split(".")[-1].split()[0])

        if self._row_factory is not None:
            self._last_results = [{c: row.get(c) for c in cols} for row in rows]
        else:
            self._last_results = [tuple(row.get(c) for c in cols) for row in rows]

    async def fetchall(self) -> list[Any]:
        return list(self._last_results)

    async def fetchone(self) -> Any:
        return self._last_results[0] if self._last_results else None


class _SessionSQLInspectingFakeConnection:
    def __init__(
        self,
        sessions: list[dict[str, Any]],
        messages: list[dict[str, Any]],
        executed: list[tuple[str, Any]],
    ) -> None:
        self._sessions = sessions
        self._messages = messages
        self._executed = executed
        self.row_factory: Any = None

    async def __aenter__(self) -> _SessionSQLInspectingFakeConnection:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        del exc_type, exc, tb

    def cursor(self, *, row_factory: Any = None) -> _SessionSQLInspectingFakeCursor:
        effective = row_factory if row_factory is not None else self.row_factory
        return _SessionSQLInspectingFakeCursor(
            self._sessions,
            self._messages,
            self._executed,
            row_factory=effective,
        )

    async def execute(self, sql: str, params: Any = None) -> _SessionSQLInspectingFakeCursor:
        cur = self.cursor()
        await cur.execute(sql, params)
        return cur

    async def commit(self) -> None:
        return None


async def test_postgres_session_store_sql_enforces_tenant_filter_and_fails_when_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C4 session proof: PostgresSessionStore filters by tenant_id in SQL; disabling filter leaks foreign messages."""
    now = datetime.now(UTC)
    sessions = [
        {
            "tenant_id": "acme",
            "session_id": "shared-sess",
            "summary": "Acme confidential summary ACME-SECRET-77",
            "summary_tokens": 8,
            "total_tokens": 28,
            "compacted_count": 0,
            "updated_at": now,
        },
    ]
    messages = [
        {
            "id": "m-acme-1",
            "tenant_id": "acme",
            "session_id": "shared-sess",
            "role": "user",
            "content": "Acme confidential message ACME-SECRET-77",
            "token_count": 10,
            "pinned": False,
            "created_at": now,
            "metadata": {},
        },
        {
            "id": "m-globex-1",
            "tenant_id": "globex",
            "session_id": "shared-sess",
            "role": "user",
            "content": "Globex message GLX-ONLY",
            "token_count": 10,
            "pinned": False,
            "created_at": now,
            "metadata": {},
        },
    ]
    executed: list[tuple[str, Any]] = []

    async def _fake_connect(*args: Any, **kwargs: Any) -> _SessionSQLInspectingFakeConnection:
        del args, kwargs
        return _SessionSQLInspectingFakeConnection(sessions, messages, executed)

    monkeypatch.setattr("psycopg.AsyncConnection.connect", _fake_connect)

    protected_manager = SessionMemoryManager(store=PostgresSessionStore(enforce_tenant_filter=True))
    globex_ctx = await protected_manager.get_context("globex", "shared-sess")
    assert all(m.tenant_id == "globex" for m in globex_ctx.messages)
    assert all("ACME-SECRET-77" not in m.content for m in globex_ctx.messages)
    assert "ACME-SECRET-77" not in globex_ctx.summary

    select_queries = [sql for sql, _ in executed if "SELECT" in sql.upper()]
    assert select_queries
    assert all(
        re.search(r"\bWHERE\b.*\btenant_id\s*=", sql, flags=re.IGNORECASE) for sql in select_queries
    )

    unprotected_manager = SessionMemoryManager(
        store=PostgresSessionStore(enforce_tenant_filter=False)
    )
    leaked_ctx = await unprotected_manager.get_context("globex", "shared-sess")
    assert any(m.tenant_id == "acme" for m in leaked_ctx.messages)
    with pytest.raises(AssertionError):
        assert all(m.tenant_id == "globex" for m in leaked_ctx.messages)


class _AsyncPaidSummarizerLLM(LLMProviderManager):
    """Async paid LLM summarizer that yields during compaction to exercise concurrency safety."""

    def __init__(self, *, sleep_seconds: float = 0.05) -> None:
        super().__init__(provider=_DummyRecordingProvider())
        self.sleep_seconds = sleep_seconds
        self.calls = 0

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
        del messages, provider, model, temperature, max_tokens, response_schema
        self.calls += 1
        await asyncio.sleep(self.sleep_seconds)
        return LLMResponse(
            content=f"Async compacted summary #{self.calls}.",
            model="gemini-3.5-flash-lite",
            provider="google",
            usage=LLMUsage(
                prompt_tokens=60,
                completion_tokens=20,
                total_tokens=80,
                cost_usd=0.0005,
            ),
            latency_ms=50.0,
        )


async def test_session_memory_concurrent_turns_during_compaction_preserve_messages_and_cost() -> (
    None
):
    """Concurrent add_turn/add_messages calls during async compaction do not lose messages and track cost."""
    llm = _AsyncPaidSummarizerLLM(sleep_seconds=0.05)
    manager = SessionMemoryManager(
        store=InMemorySessionStore(),
        llm_service=llm,
        max_messages=6,
        max_tokens=5000,
        compact_ratio=0.5,
        summary_max_tokens=600,
    )

    for idx in range(1, 4):
        await manager.add_turn(
            "acme",
            "concurrent-sess",
            user_query=f"Seed user {idx}",
            assistant_answer=f"Seed assistant {idx}",
        )

    res_a, res_b = await asyncio.gather(
        manager.add_turn(
            "acme",
            "concurrent-sess",
            user_query="Concurrent Q4",
            assistant_answer="Concurrent A4",
        ),
        manager.add_turn(
            "acme",
            "concurrent-sess",
            user_query="Concurrent Q5",
            assistant_answer="Concurrent A5",
        ),
    )

    compacted_states = [s for s in (res_a, res_b) if s.last_compaction_cost_usd > 0]
    assert len(compacted_states) >= 1
    assert compacted_states[0].last_compaction_cost_usd == pytest.approx(0.0005)
    assert compacted_states[0].last_compaction_tokens == 80

    final_state = await manager.get_context("acme", "concurrent-sess")
    contents = [m.content for m in final_state.messages]
    for expected in ("Concurrent Q4", "Concurrent A4", "Concurrent Q5", "Concurrent A5"):
        assert expected in contents
    assert final_state.compacted_count > 0
    assert "Async compacted summary #" in final_state.summary
