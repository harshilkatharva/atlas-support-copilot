"""KB retrieval and MCP tool execution engine with parallel batching and order auto-hydration."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any, Literal

from agent.models import AgentState, AgentStepTrace, PendingApprovalAction, PlanStep
from gateway.exceptions import ToolExecutionError, ToolValidationError
from gateway.observability import ObservabilityEvent, get_logger, safe_log
from mcp_server.client import MCPToolClient
from mcp_server.schemas import STATE_CHANGING_TOOLS, validate_tool_arguments
from retrieval.models import RetrievalQuery, RetrievalResult

_logger = get_logger("atlas.agent.executor")
_PARALLEL_READ_ACTIONS = frozenset({"retrieve_kb", "call_mcp_tool"})
_HISTORICAL_QUERY_RE = re.compile(
    r"\b(?:"
    r"legacy|archive|superseded|historical|earlier|older|prior|retired|pilot|"
    r"previous\s+policy|old\s+(?:policy|rule|terms|sla|window)|used\s+to|onboarding\s+pdf|"
    r"v1(?:\.0)?|2025|"
    r"(?:30|40|45)[-\s]?days?|14[-\s]?day\s+policy|"
    r"(?:150|200)[-\s]?hours?|8[-\s]?hours?\s+p1|99\.5%"
    r")\b",
    re.IGNORECASE,
)

_ToolOutcome = tuple[
    str,
    str,
    dict[str, Any],
    dict[str, Any] | None,
    str | None,
    int | None,
    float,
]


class StepExecutor:
    """Executes KB retrieval and validated MCP tool calls, including parallel read batches."""

    def __init__(self, *, retrieval_service: Any, mcp_client: MCPToolClient) -> None:
        self.retrieval_service = retrieval_service
        self.mcp_client = mcp_client

    @staticmethod
    def build_step_batches(steps: list[PlanStep]) -> list[list[PlanStep]]:
        """Group consecutive independent read steps sharing a non-None `parallel_group`."""
        batches: list[list[PlanStep]] = []
        idx = 0
        while idx < len(steps):
            step = steps[idx]
            is_parallel_read = (
                step.parallel_group is not None
                and step.action in _PARALLEL_READ_ACTIONS
                and (step.tool_name or "") not in STATE_CHANGING_TOOLS
            )
            if not is_parallel_read:
                batches.append([step])
                idx += 1
                continue

            group_id = step.parallel_group
            batch = [step]
            idx += 1
            while idx < len(steps):
                nxt = steps[idx]
                if (
                    nxt.parallel_group == group_id
                    and nxt.action in _PARALLEL_READ_ACTIONS
                    and (nxt.tool_name or "") not in STATE_CHANGING_TOOLS
                ):
                    batch.append(nxt)
                    idx += 1
                else:
                    break
            batches.append(batch)
        return batches

    async def _run_retrieve_kb_io(
        self,
        tenant_id: str,
        kb_query: str,
        *,
        top_k: int,
        search_mode: Literal["dense", "sparse", "hybrid"],
        include_superseded: bool,
    ) -> tuple[str, list[RetrievalResult], bool, float, float, int]:
        step_start = time.monotonic()
        resp = await self.retrieval_service.search(
            RetrievalQuery(
                tenant_id=tenant_id,
                query=kb_query,
                top_k=top_k,
                search_mode=search_mode,
                include_superseded=include_superseded,
            )
        )
        latency_ms = round((time.monotonic() - step_start) * 1000, 2)
        emb_cost = float(getattr(resp, "embedding_cost_usd", 0.0) or 0.0)
        emb_tokens = int(getattr(resp, "embedding_prompt_tokens", 0) or 0)
        return (
            kb_query,
            list(resp.results),
            resp.degraded_to_sparse,
            latency_ms,
            emb_cost,
            emb_tokens,
        )

    def _record_retrieve_kb_result(
        self,
        state: AgentState,
        kb_query: str,
        results: list[RetrievalResult],
        degraded_to_sparse: bool,
        latency_ms: float,
        emb_cost: float = 0.0,
        emb_tokens: int = 0,
    ) -> None:
        state.degraded_to_sparse = state.degraded_to_sparse or degraded_to_sparse
        state.prompt_tokens += emb_tokens
        state.tokens_used += emb_tokens
        state.cost_usd += emb_cost
        state.seen_kb_queries.add(kb_query.lower())
        seen_ids = {item.chunk_id for item in state.retrieved_results if item.chunk_id}
        for item in results:
            if not item.chunk_id or item.chunk_id not in seen_ids:
                state.retrieved_results.append(item)
                if item.chunk_id:
                    seen_ids.add(item.chunk_id)

        state.step_count += 1
        state.traces.append(
            AgentStepTrace(
                step_number=state.step_count,
                state="ACT",
                action="retrieve_kb",
                detail=f"Retrieved {len(results)} chunks for query='{kb_query}'.",
                latency_ms=latency_ms,
                success=True,
            )
        )

    async def execute_retrieve_kb(
        self,
        state: AgentState,
        kb_query: str,
        *,
        top_k: int = 5,
        search_mode: Literal["dense", "sparse", "hybrid"] = "hybrid",
        include_superseded: bool = False,
    ) -> None:
        """Run a tenant-scoped KB search, deduplicate chunks, and record an `ACT` trace."""
        resolved_query = (kb_query or state.query).strip()
        effective_superseded = include_superseded or bool(
            _HISTORICAL_QUERY_RE.search(state.query) or _HISTORICAL_QUERY_RE.search(resolved_query)
        )
        q, results, degraded, latency_ms, emb_cost, emb_tokens = await self._run_retrieve_kb_io(
            state.tenant_id,
            resolved_query,
            top_k=top_k,
            search_mode=search_mode,
            include_superseded=effective_superseded,
        )
        self._record_retrieve_kb_result(
            state,
            q,
            results,
            degraded,
            latency_ms,
            emb_cost=emb_cost,
            emb_tokens=emb_tokens,
        )

    async def _run_read_tool_io(
        self,
        state: AgentState,
        action: str,
        tool_name: str,
        tool_args: dict[str, Any],
    ) -> _ToolOutcome:
        step_start = time.monotonic()
        if isinstance(tool_args, dict):
            normalized_args = dict(tool_args)
            if "tenant_id" not in normalized_args:
                normalized_args["tenant_id"] = state.tenant_id
            if tool_name == "draft_refund":
                normalized_args.pop("idempotency_key", None)
        else:
            normalized_args = tool_args
        try:
            validated = validate_tool_arguments(
                tool_name,
                normalized_args,
                expected_tenant_id=state.tenant_id,
            )
        except ToolValidationError as err:
            latency_ms = round((time.monotonic() - step_start) * 1000, 2)
            return (
                "validation_error",
                tool_name,
                dict(tool_args),
                None,
                err.message,
                422,
                latency_ms,
            )

        clean_args = validated.model_dump()
        if tool_name in STATE_CHANGING_TOOLS or action == "request_approval":
            return (
                "approval_gate",
                tool_name,
                clean_args,
                None,
                None,
                None,
                round((time.monotonic() - step_start) * 1000, 2),
            )

        if tool_name == "get_order_status":
            order_id = str(clean_args.get("order_id") or "")
            if order_id in state.fetched_order_ids:
                return ("skipped_duplicate", tool_name, clean_args, None, None, None, 0.0)

        try:
            call_result = await self.mcp_client.call_tool(
                tool_name,
                clean_args,
                expected_tenant_id=state.tenant_id,
            )
        except ToolExecutionError as err:
            latency_ms = round((time.monotonic() - step_start) * 1000, 2)
            return (
                "execution_error",
                tool_name,
                clean_args,
                None,
                err.message,
                err.status_code,
                latency_ms,
            )

        return (
            "ok",
            tool_name,
            clean_args,
            dict(call_result.data),
            None,
            call_result.status_code,
            call_result.latency_ms,
        )

    def _record_tool_outcome(self, state: AgentState, outcome: _ToolOutcome) -> str | None:
        kind, tool_name, args_used, data, error_msg, status_code, latency_ms = outcome
        if kind == "skipped_duplicate":
            return None

        call_sig = f"{tool_name}:{json.dumps(args_used, sort_keys=True)}"
        state.seen_tool_calls.add(call_sig)

        if kind == "validation_error":
            state.step_count += 1
            state.validation_failed = True
            state.traces.append(
                AgentStepTrace(
                    step_number=state.step_count,
                    state="ERROR",
                    action="call_mcp_tool",
                    tool_name=tool_name or None,
                    tool_args=args_used,
                    detail=f"Tool argument validation rejected: {error_msg}",
                    latency_ms=latency_ms,
                    success=False,
                )
            )
            state.tool_outputs.append({"tool_name": tool_name, "ok": False, "error": error_msg})
            return None

        if kind == "approval_gate":
            state.step_count += 1
            state.status = "awaiting_approval"
            state.pending_action = PendingApprovalAction(
                tool_name="draft_refund",
                tool_args=args_used,
                review_status="pending_human_review",
            )
            state.traces.append(
                AgentStepTrace(
                    step_number=state.step_count,
                    state="APPROVAL_GATE",
                    action="request_approval",
                    tool_name="draft_refund",
                    tool_args=args_used,
                    detail="Paused prior to state-changing draft_refund pending human approval.",
                    latency_ms=latency_ms,
                    success=True,
                )
            )
            safe_log(
                _logger,
                logging.INFO,
                "Paused agent run at APPROVAL_GATE for draft_refund",
                event=ObservabilityEvent.AGENT_APPROVAL_GATE,
                request_id=state.request_id,
                tenant_id=state.tenant_id,
                session_id=state.session_id,
                order_id=args_used.get("order_id"),
                amount_usd=args_used.get("amount_usd"),
            )
            return None

        if kind == "execution_error":
            state.step_count += 1
            state.traces.append(
                AgentStepTrace(
                    step_number=state.step_count,
                    state="ERROR",
                    action="call_mcp_tool",
                    tool_name=tool_name,
                    tool_args=args_used,
                    detail=error_msg or "Tool execution error.",
                    latency_ms=latency_ms,
                    success=False,
                )
            )
            state.tool_outputs.append(
                {
                    "tool_name": tool_name,
                    "ok": False,
                    "status_code": status_code,
                    "error": error_msg,
                }
            )
            return None

        state.step_count += 1
        state.traces.append(
            AgentStepTrace(
                step_number=state.step_count,
                state="ACT",
                action="call_mcp_tool",
                tool_name=tool_name,
                tool_args=args_used,
                detail=f"Executed {tool_name} successfully.",
                latency_ms=latency_ms,
                success=True,
            )
        )
        payload = data or {}
        state.tool_outputs.append({"tool_name": tool_name, "ok": True, "data": payload})

        if tool_name == "get_order_status":
            resolved_order = str(payload.get("order_id") or args_used.get("order_id") or "").strip()
            if resolved_order:
                state.fetched_order_ids.add(resolved_order)
            return None

        if tool_name == "get_ticket":
            linked_order = str(payload.get("order_id") or "").strip()
            if linked_order and linked_order not in state.fetched_order_ids:
                return linked_order
        return None

    async def execute_tool_call(
        self,
        state: AgentState,
        action: str,
        tool_name: str,
        tool_args: dict[str, Any],
    ) -> str | None:
        """Validate and execute one MCP tool call (or enter `APPROVAL_GATE`), returning linked `order_id`."""
        outcome = await self._run_read_tool_io(state, action, tool_name, tool_args)
        return self._record_tool_outcome(state, outcome)

    async def auto_hydrate_order(self, state: AgentState, order_id: str) -> None:
        """Deterministically fetch `get_order_status` for a ticket-linked `order_id` once."""
        clean_id = order_id.strip()
        if not clean_id or clean_id in state.fetched_order_ids:
            return
        await self.execute_tool_call(
            state,
            "call_mcp_tool",
            "get_order_status",
            {"tenant_id": state.tenant_id, "order_id": clean_id},
        )

    async def execute_batch(
        self,
        state: AgentState,
        batch: list[PlanStep],
        *,
        top_k: int = 5,
        search_mode: Literal["dense", "sparse", "hybrid"] = "hybrid",
        include_superseded: bool = False,
    ) -> list[str]:
        """Execute 1 or more read steps (concurrently via `asyncio.gather` when batched)."""
        if len(batch) == 1:
            step = batch[0]
            if step.action == "retrieve_kb":
                await self.execute_retrieve_kb(
                    state,
                    (step.kb_query or state.query).strip(),
                    top_k=top_k,
                    search_mode=search_mode,
                    include_superseded=include_superseded,
                )
                return []

            linked = await self.execute_tool_call(
                state,
                step.action,
                step.tool_name or "",
                step.tool_args,
            )
            return [linked] if linked is not None else []

        coros: list[Any] = []
        for step in batch:
            if step.action == "retrieve_kb":
                coros.append(
                    self._run_retrieve_kb_io(
                        state.tenant_id,
                        (step.kb_query or state.query).strip(),
                        top_k=top_k,
                        search_mode=search_mode,
                        include_superseded=include_superseded,
                    )
                )
            else:
                coros.append(
                    self._run_read_tool_io(
                        state,
                        step.action,
                        step.tool_name or "",
                        step.tool_args,
                    )
                )

        results = await asyncio.gather(*coros)
        linked_orders: list[str] = []
        for step, outcome in zip(batch, results, strict=True):
            if step.action == "retrieve_kb":
                q, chunks, degraded, latency_ms, emb_cost, emb_tokens = outcome
                self._record_retrieve_kb_result(
                    state,
                    q,
                    chunks,
                    degraded,
                    latency_ms,
                    emb_cost=emb_cost,
                    emb_tokens=emb_tokens,
                )
            else:
                linked = self._record_tool_outcome(state, outcome)
                if linked is not None and linked not in linked_orders:
                    linked_orders.append(linked)
        return linked_orders


__all__ = ["StepExecutor"]
