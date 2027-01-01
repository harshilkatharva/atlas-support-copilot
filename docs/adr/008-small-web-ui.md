# ADR-008: Small Web UI (Tier 1 Bonus Feature)

- **Status:** Accepted (Amended — Agent Mode & Approval Restore)
- **Date:** 2026-12-09
- **Last Updated:** 2027-01-01
- **Requirements Covered:** Tier 1 Selected Bonus (Small Web UI), `C1`, `C7`, `A4`

## Context
A small web UI was selected as an explicit bonus feature integrated into **Tier 1 (`M4`)**. It must let users/reviewers select a tenant (`acme`, `globex`, `initech`, `soylent`), chat over SSE streaming (`C7`), inspect citations (`C5`) and session history (`C6`), and approve/reject paused HITL requests (`A4`) with a description returned to the session—without bloating the Docker Compose stack or adding frontend build tooling complexity.

## Decision
Serve a **lightweight, zero-build Web UI** directly from the FastAPI service (`GET /` or `GET /ui` via FastAPI `StaticFiles` / Jinja or plain HTML+CSS+vanilla ES modules in `app/static/`):
1. **Tenant & Session Controls:** Dropdown for registered tenants (`acme`, `globex`, `initech`, `soylent`), session ID selector/new session button, and live message history showing compacted summary indicator when triggered.
2. **Streaming Chat & Citations (`C5`, `C7`):** Consumes `POST /chat` with `stream: true` (`text/event-stream`) using `fetch` + `ReadableStream` to render tokens incrementally and display expandable source citations (`doc_id`, `section`, `version`).
3. **Human-in-the-Loop Review Panel (`A4`):** When `approval_required` arrives, renders the paused action details (`approval_id`, `tool`, `arguments`) with **Approve / Reject** buttons and a **Description / Comment** input calling `POST /approvals/{approval_id}/decision`, then appends the returned decision + description into the active session view.

## Alternatives Considered
- **Separate React/Next.js/Vite container:** Adds Node.js build steps, extra Dockerfile/Compose container, and CORS configuration overhead for a small internal support UI.
- **Gradio / Streamlit:** Harder to customize clean SSE token streaming + inline HITL approval state alongside FastAPI routes without running a second Python server.

## Consequences
- **Positive:** Zero extra container or Node toolchain, clean `docker compose up` startup, direct access to FastAPI SSE and approval endpoints, and easy live inspection.
- **Negative:** UI styling and state remain intentionally minimal (vanilla HTML/CSS/JS), appropriate for a compact support console.

## Update / Amendment (Runtime Agent Wiring & Approval Restore)
- **Amendment Date:** 2027-01-01
- **`app/static/app.js` Alignment:** The Web UI sends `mode: "agent"` on streaming `/chat` requests, includes a **Reviewer ID** field (`approval-reviewer`) alongside the decision comment field in the HITL panel, calls `GET /approvals?session_id=...` during history reload to restore pending approvals across page refreshes, and renders saved `metadata.citations` returned by `GET /sessions/{session_id}`.
