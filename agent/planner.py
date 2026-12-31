"""Inspectable multi-step planner generating ExecutionPlan before execution."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

from agent.models import ExecutionPlan, build_chat_messages_with_history
from gateway.exceptions import ToolValidationError
from gateway.llm.models import LLMUsage
from gateway.observability import ObservabilityEvent, get_logger, safe_log
from mcp_server.client import MCPToolSpec
from memory.models import MemoryMessage
from prompts.manager import PromptTemplateManager

_logger = get_logger("atlas.agent.planner")


def _validate_planned_tools(
    plan: ExecutionPlan,
    available_tools: list[MCPToolSpec],
) -> None:
    """Verify every tool step in a generated ExecutionPlan names a discovered MCP tool."""
    allowed_names = {tool.name for tool in available_tools if tool.name}
    for step in plan.steps:
        if step.action not in {"call_mcp_tool", "request_approval"}:
            continue
        tool_name = (step.tool_name or "").strip()
        if not tool_name:
            raise ToolValidationError(
                f"Plan step {step.step_id} with action '{step.action}' must specify tool_name."
            )
        if allowed_names and tool_name not in allowed_names:
            raise ToolValidationError(
                f"Plan step {step.step_id} selected unavailable tool '{tool_name}'. "
                f"Allowed tools: {sorted(allowed_names)}."
            )
        step.tool_name = tool_name


class AgentPlanner:
    """Produces and logs a structured ExecutionPlan using versioned Jinja2 templates."""

    def __init__(
        self,
        llm_service: Any,
        prompt_manager: PromptTemplateManager | None = None,
    ) -> None:
        self.llm_service = llm_service
        self.prompt_manager = prompt_manager or PromptTemplateManager()
        self.last_llm_response: Any = None

    async def create_plan(
        self,
        *,
        request_id: str,
        tenant_id: str,
        query: str,
        available_tools: list[MCPToolSpec],
        session_summary: str = "",
        session_messages: Sequence[MemoryMessage] | None = None,
    ) -> tuple[ExecutionPlan, LLMUsage]:
        """Generate an ExecutionPlan via the LLM gateway and log it before execution."""
        sys_prompt, user_prompt = self.prompt_manager.render_agent_planner_prompts(
            tenant_id=tenant_id,
            query=query,
            available_tools=available_tools,
            session_summary=session_summary,
        )
        messages = build_chat_messages_with_history(sys_prompt, user_prompt, session_messages)
        response = await self.llm_service.complete(
            messages,
            response_schema=ExecutionPlan,
        )
        self.last_llm_response = response

        if isinstance(response.parsed, ExecutionPlan):
            plan = response.parsed
        else:
            plan = ExecutionPlan.model_validate_json(response.content)

        _validate_planned_tools(plan, available_tools)

        safe_log(
            _logger,
            logging.INFO,
            f"Created execution plan intent={plan.intent} steps={len(plan.steps)}",
            event=ObservabilityEvent.AGENT_PLAN_CREATED,
            request_id=request_id,
            tenant_id=tenant_id,
            intent=plan.intent,
            reasoning=plan.reasoning,
            step_count=len(plan.steps),
            steps=[step.model_dump() for step in plan.steps],
        )
        return plan, response.usage


__all__ = ["AgentPlanner"]
