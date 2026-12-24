"""Blind unit tests for bounded evidence reflection (agent.reflector & AgentRuntime)."""

from __future__ import annotations

import time
from typing import Any

from pydantic import BaseModel

from agent import (
    AgentRuntime,
    ReflectionTrace,
    ReflectionVerdict,
)
from agent import (
    EvidenceReflector as ExportedEvidenceReflector,
)
from agent.guards import ExecutionBudgetGuard
from agent.models import AgentState, ExecutionPlan, PlanStep
from agent.reflector import EvidenceReflector
from app.schemas import Citation
from core.config import get_settings
from gateway.llm.manager import LLMProviderManager
from gateway.llm.models import ChatMessage, LLMResponse, LLMUsage
from rag.models import GroundedAnswerOutput
from tests.unit.agent.conftest import (
    DummyLLMProvider,
    make_mcp_client,
    make_retrieval_service,
    make_sample_chunk,
)


class _ReflectorScriptedLLM(LLMProviderManager):
    """Scripted LLM supporting ExecutionPlan, GroundedAnswerOutput, and ReflectionVerdict."""

    def __init__(
        self,
        verdicts: list[ReflectionVerdict],
        *,
        plan: ExecutionPlan | None = None,
        draft: GroundedAnswerOutput | None = None,
    ) -> None:
        super().__init__(provider=DummyLLMProvider())
        self._verdicts = list(verdicts)
        self._plan = plan
        self._draft = draft
        self.reflect_calls = 0

    async def complete(
        self,
        messages: list[ChatMessage],
        *,
        response_schema: type[BaseModel] | None = None,
        **_: Any,
    ) -> LLMResponse:
        if response_schema is ExecutionPlan and self._plan is not None:
            parsed: BaseModel = self._plan
        elif response_schema is ReflectionVerdict:
            self.reflect_calls += 1
            parsed = self._verdicts.pop(0) if self._verdicts else ReflectionVerdict(passed=True)
        else:
            parsed = self._draft or GroundedAnswerOutput(
                answer="Draft.", cited_chunk_ids=["acme-c1"]
            )
        return LLMResponse(
            content=parsed.model_dump_json(),
            model="gemini-3.5-flash-lite",
            provider="google",
            usage=LLMUsage(
                prompt_tokens=40, completion_tokens=20, total_tokens=60, cost_usd=0.00002
            ),
            latency_ms=2.0,
            parsed=parsed,
        )


def _state_with_evidence() -> AgentState:
    c1 = make_sample_chunk(chunk_id="acme-c1", content="14 calendar days.")
    c2 = make_sample_chunk(
        chunk_id="acme-c2", section="Compute Limit", content="<= 100 compute hours."
    )
    return AgentState(
        request_id="req-reflect",
        tenant_id="acme",
        session_id="reflect-sess",
        query="What are Acme refund limits?",
        retrieved_results=[c1, c2],
        tool_outputs=[
            {"tool": "get_order_status", "data": {"order_id": "ORD-1042", "status": "paid"}}
        ],
    )


async def test_reflector_immediate_pass_keeps_draft_and_tracks_usage() -> None:
    """Immediate passed=True leaves answer unchanged with revision_count=0 and REFLECT trace."""
    assert ExportedEvidenceReflector is EvidenceReflector
    assert get_settings().max_reflection_revisions == 2

    state = _state_with_evidence()
    llm = _ReflectorScriptedLLM([ReflectionVerdict(passed=True)])
    draft = GroundedAnswerOutput(
        answer="14 days and <= 100 compute hours.",
        sufficient_context=True,
        cited_chunk_ids=["acme-c1"],
    )
    cites = [
        Citation(doc_id="acme-refund-v2", chunk_id="acme-c1", section="Eligibility", version="2.0")
    ]

    out, out_cites, trace = await EvidenceReflector(llm_service=llm).verify_and_revise(
        state, draft, citations=cites
    )
    assert isinstance(trace, ReflectionTrace)
    assert out.answer == "14 days and <= 100 compute hours." and len(out_cites) == 1
    assert trace.revision_count == 0 and trace.revised is False
    assert trace.initial_answer == trace.final_answer
    assert state.tokens_used == 60 and state.cost_usd > 0.0
    assert any(t.state == "REFLECT" for t in state.traces)


async def test_reflector_revises_draft_updates_citations_and_caps_max_revisions() -> None:
    """Failing verdicts trigger bounded revisions (<= max_revisions) and resolve cited_chunk_ids."""
    state = _state_with_evidence()
    llm = _ReflectorScriptedLLM(
        [
            ReflectionVerdict(
                passed=False,
                issues=["Missing 100h cap"],
                revised_answer="Eligible within 14 days and <= 100 compute hours.",
                cited_chunk_ids=["acme-c2"],
            ),
            ReflectionVerdict(
                passed=False,
                issues=["Include citation order clarity"],
                revised_answer="ORD-1042 qualifies within 14 days and <= 100 compute hours.",
                cited_chunk_ids=["acme-c1", "acme-c2"],
            ),
            ReflectionVerdict(
                passed=False, issues=["Never exceeds cap"], revised_answer="Should not run"
            ),
        ]
    )
    draft = GroundedAnswerOutput(answer="Initial incomplete draft.", sufficient_context=True)
    reflector = EvidenceReflector(llm_service=llm, max_revisions=2)

    out, out_cites, trace = await reflector.verify_and_revise(state, draft, citations=[])
    assert trace.revision_count == 2 and trace.revised is True
    assert trace.initial_answer == "Initial incomplete draft."
    assert trace.final_answer == out.answer and trace.initial_answer != trace.final_answer
    assert "ORD-1042 qualifies" in out.answer and "Should not run" not in out.answer
    assert "Missing 100h cap" in trace.issues_found
    assert [c.chunk_id for c in out_cites] == ["acme-c1", "acme-c2"]


async def test_reflector_abstain_downgrade_and_agent_runtime_integration() -> None:
    """should_abstain=True clears fallback citations; AgentRuntime populates result.reflection."""
    state = _state_with_evidence()
    abstain_llm = _ReflectorScriptedLLM(
        [
            ReflectionVerdict(
                passed=False,
                issues=["Unsupported claim"],
                should_abstain=True,
                revised_answer="Insufficient verified evidence.",
            )
        ]
    )
    cites = [
        Citation(doc_id="acme-refund-v2", chunk_id="acme-c1", section="Eligibility", version="2.0")
    ]
    ab_out, ab_cites, ab_trace = await EvidenceReflector(llm_service=abstain_llm).verify_and_revise(
        state,
        GroundedAnswerOutput(answer="Unsupported guess.", sufficient_context=True),
        citations=cites,
    )
    assert ab_out.sufficient_context is False and ab_cites == [] and ab_trace.revised is True

    ret, _ = make_retrieval_service([make_sample_chunk()])
    mcp, _ = make_mcp_client()
    rt_llm = _ReflectorScriptedLLM(
        [
            ReflectionVerdict(
                passed=False,
                issues=["Tighten wording"],
                revised_answer="Verified: 14 calendar days and <= 100 compute hours.",
                cited_chunk_ids=["acme-c1"],
            ),
            ReflectionVerdict(passed=True),
        ],
        plan=ExecutionPlan(
            intent="kb_only",
            steps=[
                PlanStep(step_id=1, action="retrieve_kb", kb_query="refund"),
                PlanStep(step_id=2, action="synthesize"),
            ],
        ),
        draft=GroundedAnswerOutput(answer="Draft 14 days.", cited_chunk_ids=["acme-c1"]),
    )
    res = await AgentRuntime(
        retrieval_service=ret,
        mcp_client=mcp,
        llm_service=rt_llm,
        reflector=EvidenceReflector(llm_service=rt_llm, max_revisions=2),
    ).run(
        request_id="req-rt-reflect",
        tenant_id="acme",
        session_id="reflect-rt",
        query="Refund policy?",
    )

    assert res.reflection is not None and res.reflection.revised is True
    assert res.reflection.revision_count == 1
    assert res.answer == "Verified: 14 calendar days and <= 100 compute hours."
    assert any(t.state == "REFLECT" for t in res.traces)


async def test_reflector_skips_or_stops_when_budget_guard_tokens_or_wall_clock_exhausted() -> None:
    """EvidenceReflector skips LLM calls when token or wall_clock budget is already exhausted."""
    cites = [
        Citation(doc_id="acme-refund-v2", chunk_id="acme-c1", section="Eligibility", version="2.0")
    ]
    draft = GroundedAnswerOutput(
        answer="14 calendar days.",
        sufficient_context=True,
        cited_chunk_ids=["acme-c1"],
    )

    # 1. Tokens already at/over max_tokens_per_request=100 -> 0 LLM calls.
    tok_state = _state_with_evidence()
    tok_state.tokens_used = 100
    tok_llm = _ReflectorScriptedLLM(
        [ReflectionVerdict(passed=False, revised_answer="Should not run")]
    )
    tok_out, tok_cites, tok_trace = await EvidenceReflector(llm_service=tok_llm).verify_and_revise(
        tok_state,
        draft,
        citations=cites,
        budget_guard=ExecutionBudgetGuard(max_tokens_per_request=100),
        run_start=time.monotonic(),
    )
    assert tok_llm.reflect_calls == 0
    assert tok_out.answer == draft.answer
    assert tok_cites == cites
    assert tok_trace.revision_count == 0 and tok_trace.revised is False

    # 2. Wall clock already elapsed -> 0 LLM calls.
    time_state = _state_with_evidence()
    time_llm = _ReflectorScriptedLLM(
        [ReflectionVerdict(passed=False, revised_answer="Should not run")]
    )
    time_out, time_cites, time_trace = await EvidenceReflector(
        llm_service=time_llm
    ).verify_and_revise(
        time_state,
        draft,
        citations=cites,
        budget_guard=ExecutionBudgetGuard(max_tokens_per_request=1000, max_wall_clock_seconds=1.0),
        run_start=time.monotonic() - 2.0,
    )
    assert time_llm.reflect_calls == 0
    assert time_out.answer == draft.answer
    assert time_cites == cites
    assert time_trace.revision_count == 0 and time_trace.revised is False

    # 3. Inter-round exhaustion: 1st call pushes tokens_used >= 100, stopping before 2nd round.
    mid_state = _state_with_evidence()
    mid_state.tokens_used = 50
    mid_llm = _ReflectorScriptedLLM(
        [
            ReflectionVerdict(
                passed=False,
                issues=["Round 1"],
                revised_answer="Revised once.",
                cited_chunk_ids=["acme-c1"],
            ),
            ReflectionVerdict(
                passed=False,
                issues=["Round 2 should not run"],
                revised_answer="Revised twice.",
                cited_chunk_ids=["acme-c1"],
            ),
        ]
    )
    mid_out, _, mid_trace = await EvidenceReflector(
        llm_service=mid_llm, max_revisions=2
    ).verify_and_revise(
        mid_state,
        draft,
        citations=cites,
        budget_guard=ExecutionBudgetGuard(max_tokens_per_request=100),
        run_start=time.monotonic(),
    )
    assert mid_llm.reflect_calls == 1
    assert mid_out.answer == "Revised once."
    assert mid_trace.revision_count == 1
