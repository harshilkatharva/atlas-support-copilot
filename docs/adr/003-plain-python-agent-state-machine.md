# ADR-003: Plain Python Async Agent State Machine

- **Status:** Accepted (User Confirmed)
- **Date:** 2026-12-09
- **Requirements Covered:** `A1`, `A2`, `A3`, `A4`, `A5`, `A6`, `A7`

## Context
Atlas must decide between answering from the KB vs. calling MCP tools (`get_ticket`, `get_order_status`, `draft_refund`), emit an inspectable multi-step plan (`A3`), enforce hard caps on steps, tokens, and wall-clock time (`A2`), pause/resume on human approval (`A4`), run bounded reflection (`A5`), validate tool arguments (`A7`), and remain 100% transparent and inspectable line-by-line.

## Decision
Implement the agent runtime (`agent/`) as a **plain Python 3.12+ `asyncio` state machine** backed by **Pydantic v2** state models (`AgentState`, `ExecutionPlan`, `AgentStepTrace`), rather than LangGraph, LangChain `AgentExecutor`, or LlamaIndex Agent workflows.

The explicit state transitions are:
1. `PLAN`: Generate and validate a structured `ExecutionPlan` (`intent`, `steps[]`) via `gateway/` and log it in the request trace (`A3`).
2. `ACT` (bounded loop): Execute next step (`retrieve_kb` or `call_mcp_tool` with Pydantic-validated arguments `A7`), checking `step_count < MAX_AGENT_STEPS`, `tokens_used < MAX_TOKENS_PER_REQUEST`, and `elapsed < MAX_WALL_CLOCK_SECONDS` before every iteration (`A2`).
3. `APPROVAL_GATE`: If the selected tool is state-changing (`draft_refund`), persist checkpoint state in Postgres and pause (`A4`).
4. `SYNTHESIZE & REFLECT`: Draft grounded response with citations; run bounded reflection (`MAX_REFLECTION_REVISIONS`) comparing claims against retrieved KB chunks + tool outputs, revising or switching to explicit abstention if unsupported (`A5`, `C5`).

## Alternatives Considered
- **LangGraph:** Provides built-in checkpointing, but introduces graph DSL abstractions and framework version overhead that obscure simple caps, custom reflection, and pause-response formatting.
- **LangChain / LlamaIndex Agent Runners:** Harder to enforce strict per-request token/wall-clock caps and custom JSON pause responses cleanly. (LlamaIndex is still used strictly where it shines: document parsing in `ingest/` per ADR-001.)

## Consequences
- **Positive:** Every line of orchestration, cap enforcement, error handling, and checkpoint serialization is explicit, unit-testable with `pytest`, and straightforward to inspect and modify.
- **Negative:** Requires ~250–350 lines of handwritten state-machine and JSONB checkpoint serialization code instead of framework boilerplate.
