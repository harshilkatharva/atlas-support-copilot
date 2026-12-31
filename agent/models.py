"""Pydantic v2 state, plan, refinement, trace, and result models for the Atlas agent runtime."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, Field

from app.schemas import Citation
from gateway.llm.models import ChatMessage
from memory.models import MemoryMessage, SessionState
from retrieval.models import RetrievalResult

_REFUND_INTENT_RE = re.compile(
    r"\b(?:refund\w*|money[\s-]+back|credit\s+back|reimburs\w*|cancel(?:lation)?|draft_refund)\b",
    re.IGNORECASE,
)


def has_user_refund_intent(
    state: AgentState,
    session_state: SessionState | None = None,
) -> bool:
    """Return True only if live user query, prior user turns, or refund_workflow plan requests a refund."""
    if state.plan is not None and state.plan.intent == "refund_workflow":
        return True
    if _REFUND_INTENT_RE.search(state.query):
        return True
    if session_state is not None:
        for turn in session_state.messages:
            if turn.role == "user" and _REFUND_INTENT_RE.search(turn.content):
                return True
    return False


def build_chat_messages_with_history(
    system_prompt: str,
    user_prompt: str,
    session_messages: Sequence[MemoryMessage] | None = None,
) -> list[ChatMessage]:
    """Assemble `[system, *user_assistant_history, user]` chat messages for agent stages."""
    messages: list[ChatMessage] = [ChatMessage(role="system", content=system_prompt)]
    if session_messages:
        for turn in session_messages:
            if turn.role in {"user", "assistant"}:
                messages.append(
                    ChatMessage(role=turn.role, content=turn.content, pinned=turn.pinned)
                )
    messages.append(ChatMessage(role="user", content=user_prompt))
    return messages


def _none_to_empty_dict(value: Any) -> Any:
    return {} if value is None else value


def _none_to_empty_list(value: Any) -> Any:
    return [] if value is None else value


def _none_to_false(value: Any) -> bool:
    return False if value is None else bool(value)


_NonNullDict = Annotated[dict[str, Any], BeforeValidator(_none_to_empty_dict)]
_NonNullStrList = Annotated[list[str], BeforeValidator(_none_to_empty_list)]
_NonNullFalse = Annotated[bool, BeforeValidator(_none_to_false)]


class PlanStep(BaseModel):
    """Single planned action inside an inspectable ExecutionPlan."""

    step_id: int = Field(ge=1)
    action: Literal["retrieve_kb", "call_mcp_tool", "request_approval", "ask_user", "synthesize"]
    rationale: str = ""
    tool_name: str | None = None
    tool_args: _NonNullDict = Field(default_factory=dict)
    kb_query: str | None = None
    parallel_group: int | None = None
    question: str | None = None


class ExecutionPlan(BaseModel):
    """Inspectable multi-step plan generated and logged prior to step execution."""

    intent: Literal[
        "kb_only",
        "tool_lookup",
        "refund_workflow",
        "needs_clarification",
        "out_of_scope",
    ]
    reasoning: str = ""
    steps: list[PlanStep] = Field(default_factory=list)


class NextStepDecision(BaseModel):
    """Structured observation-driven refinement step produced after reading tool/KB outputs."""

    action: Literal["retrieve_kb", "call_mcp_tool", "request_approval", "ask_user", "done"]
    rationale: str = ""
    kb_query: str | None = None
    tool_name: str | None = None
    tool_args: _NonNullDict = Field(default_factory=dict)
    question: str | None = None
    skip_remaining_approvals: _NonNullFalse = False


class AgentStepTrace(BaseModel):
    """Audit record for a single state-machine step execution."""

    step_number: int = Field(ge=0)
    state: Literal[
        "PLAN",
        "ACT",
        "REFINE",
        "APPROVAL_GATE",
        "ASK_USER",
        "SYNTHESIZE",
        "REFLECT",
        "CAP_EXCEEDED",
        "ERROR",
    ]
    action: str
    detail: str = ""
    tool_name: str | None = None
    tool_args: dict[str, Any] | None = None
    tokens_used: int = 0
    latency_ms: float = 0.0
    success: bool = True


class ReflectionVerdict(BaseModel):
    """Structured verdict produced by bounded evidence reflection."""

    passed: bool
    issues: _NonNullStrList = Field(default_factory=list)
    revised_answer: str | None = None
    cited_chunk_ids: _NonNullStrList = Field(default_factory=list)
    should_abstain: bool = False


class ReflectionTrace(BaseModel):
    """Audit summary of bounded evidence reflection iterations on an agent run."""

    revision_count: int = Field(default=0, ge=0)
    initial_answer: str
    final_answer: str
    issues_found: list[str] = Field(default_factory=list)
    revised: bool = False


class PendingApprovalAction(BaseModel):
    """Pending state-changing tool call awaiting human reviewer approval."""

    approval_id: str | None = None
    tool_name: Literal["draft_refund"] = "draft_refund"
    tool_args: dict[str, Any]
    review_status: Literal["pending_human_review"] = "pending_human_review"
    resume_endpoint: str | None = None


class AgentState(BaseModel):
    """Mutable working state carried across steps of a single agent run."""

    request_id: str
    tenant_id: str
    session_id: str
    query: str
    plan: ExecutionPlan | None = None
    step_count: int = 0
    tokens_used: int = 0
    cost_usd: float = 0.0
    retrieved_results: list[RetrievalResult] = Field(default_factory=list)
    tool_outputs: list[dict[str, Any]] = Field(default_factory=list)
    traces: list[AgentStepTrace] = Field(default_factory=list)
    pending_action: PendingApprovalAction | None = None
    fetched_order_ids: set[str] = Field(default_factory=set)
    seen_kb_queries: set[str] = Field(default_factory=set)
    seen_tool_calls: set[str] = Field(default_factory=set)
    degraded_to_sparse: bool = False
    validation_failed: bool = False
    prompt_tokens: int = 0
    completion_tokens: int = 0
    model: str = ""
    provider: str = ""
    fallback_used: bool = False
    status: Literal[
        "running",
        "completed",
        "awaiting_approval",
        "awaiting_user_input",
        "cap_exceeded",
        "abstained",
        "failed",
    ] = "running"
    cap_exceeded_reason: Literal["steps", "tokens", "wall_clock"] | None = None

    def record_llm_response(self, response: Any) -> None:
        """Accumulate token/cost usage and capture provider/model/fallback telemetry."""
        usage = getattr(response, "usage", None)
        if usage is not None:
            self.prompt_tokens += int(getattr(usage, "prompt_tokens", 0) or 0)
            self.completion_tokens += int(getattr(usage, "completion_tokens", 0) or 0)
            self.tokens_used += int(getattr(usage, "total_tokens", 0) or 0)
            self.cost_usd += float(getattr(usage, "cost_usd", 0.0) or 0.0)
        resp_model = str(getattr(response, "model", "") or "").strip()
        resp_provider = str(getattr(response, "provider", "") or "").strip()
        if resp_model:
            self.model = resp_model
        if resp_provider:
            self.provider = resp_provider
        if bool(getattr(response, "fallback_used", False)):
            self.fallback_used = True


class AgentRunResult(BaseModel):
    """Final structured output returned by AgentRuntime.run."""

    request_id: str
    tenant_id: str
    session_id: str
    answer: str
    citations: list[Citation] = Field(default_factory=list)
    abstained: bool = False
    status: Literal[
        "completed",
        "awaiting_approval",
        "awaiting_user_input",
        "cap_exceeded",
        "abstained",
        "failed",
    ] = "completed"
    cap_exceeded_reason: Literal["steps", "tokens", "wall_clock"] | None = None
    plan: ExecutionPlan | None = None
    pending_action: PendingApprovalAction | None = None
    traces: list[AgentStepTrace] = Field(default_factory=list)
    retrieved_results: list[RetrievalResult] = Field(default_factory=list)
    tool_outputs: list[dict[str, Any]] = Field(default_factory=list)
    step_count: int = 0
    tokens_used: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    model: str = ""
    provider: str = ""
    fallback_used: bool = False
    latency_ms: float = 0.0
    degraded_to_sparse: bool = False
    guardrail_triggered: bool = False
    user_pinned: bool = False
    pin_reason: str = ""
    session_summary: str = ""
    compacted: bool = False
    reflection: ReflectionTrace | None = None


__all__ = [
    "AgentRunResult",
    "AgentState",
    "AgentStepTrace",
    "ExecutionPlan",
    "NextStepDecision",
    "PendingApprovalAction",
    "PlanStep",
    "ReflectionTrace",
    "ReflectionVerdict",
    "build_chat_messages_with_history",
    "has_user_refund_intent",
]
