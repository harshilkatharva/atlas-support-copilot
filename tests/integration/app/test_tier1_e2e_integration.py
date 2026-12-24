"""Live Tier 1 end-to-end integration test (FastAPI + Postgres + Gemini embeddings & chat).

Gated by INTEGRATION_TEST=1 (via tests/conftest.py).
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest

from app.main import create_app
from app.sse_client import parse_sse_lines
from core.config import get_settings, reset_settings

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


def _require_live_config() -> tuple[str, str]:
    """Validate GEMINI_API_KEY and DATABASE_URL loudly when INTEGRATION_TEST=1 is active."""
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

    database_url = (os.getenv("DATABASE_URL") or settings.database_url).strip()
    if not database_url:
        pytest.fail("INTEGRATION_TEST=1 requires DATABASE_URL in .env or the environment.")
    return api_key, database_url


async def test_tier1_end_to_end_ingest_chat_citations_abstain_memory_and_sse(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real FastAPI + Postgres + Gemini E2E across /healthz, /readyz, /ingest, /chat, /sessions, and SSE."""
    _, database_url = _require_live_config()
    run_tag = uuid.uuid4().hex[:8]

    kb_dir = tmp_path / "kb"
    admin_ingest_key = f"it-admin-{run_tag}"
    monkeypatch.setenv("INGEST_KB_ROOT", str(kb_dir))
    monkeypatch.setenv("INGEST_ADMIN_API_KEY", admin_ingest_key)
    reset_settings()
    acme_dir = kb_dir / "acme"
    globex_dir = kb_dir / "globex"
    acme_dir.mkdir(parents=True)
    globex_dir.mkdir(parents=True)

    acme_doc_id = f"acme-e2e-refund-{run_tag}"
    globex_doc_id = f"globex-e2e-nccl-{run_tag}"
    session_id = f"e2e-sess-{run_tag}"
    sse_session_id = f"e2e-sse-{run_tag}"

    (acme_dir / "01_refund_policy.md").write_text(
        "---\n"
        "tenant: acme\n"
        f"doc_id: {acme_doc_id}\n"
        "title: Acme E2E Refund Policy v2.0\n"
        "doc_type: refund_policy\n"
        "version: '2.0'\n"
        "effective_date: '2026-06-01'\n"
        "status: active\n"
        "---\n\n"
        "# Refund Eligibility\n"
        "Acme Pro customers qualify for a full refund within 14 calendar days of purchase "
        "when total compute usage is at most 100 compute hours.\n",
        encoding="utf-8",
    )
    (globex_dir / "01_nccl_runbook.md").write_text(
        "---\n"
        "tenant: globex\n"
        f"doc_id: {globex_doc_id}\n"
        "title: Globex NCCL Triage Runbook\n"
        "doc_type: runbook\n"
        "version: '2.0'\n"
        "effective_date: '2026-08-01'\n"
        "status: active\n"
        "---\n\n"
        "# InfiniBand Recovery\n"
        "Error GLX-NCCL-003 requires resetting the InfiniBand HCA port on affected GPU nodes.\n",
        encoding="utf-8",
    )

    app = create_app()
    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
                timeout=60.0,
            ) as client,
        ):
            health = await client.get("/healthz")
            assert health.status_code == 200
            assert health.json()["status"] == "ok"

            ready = await client.get("/readyz")
            assert ready.status_code == 200

            ingest_resp = await client.post(
                "/ingest",
                headers={"X-Tenant-ID": "all", "X-API-Key": admin_ingest_key},
                json={"tenant_id": "all", "path": str(kb_dir), "force_reindex": True},
            )
            assert ingest_resp.status_code == 200
            ingest_data = ingest_resp.json()
            assert ingest_data["documents_processed"] == 2
            assert ingest_data["chunks_created"] >= 2

            # Grounded chat with citations.
            chat_resp = await client.post(
                "/chat",
                headers={"X-Tenant-ID": "acme"},
                json={
                    "query": "How many calendar days and compute hours are in Acme's refund eligibility policy?",
                    "session_id": session_id,
                    "stream": False,
                },
            )
            assert chat_resp.status_code == 200
            chat_data = chat_resp.json()
            assert chat_data["tenant_id"] == "acme"
            assert chat_data["abstained"] is False
            assert "user_pinned" in chat_data
            assert isinstance(chat_data["user_pinned"], bool)
            assert "pin_reason" in chat_data
            assert isinstance(chat_data["pin_reason"], str)
            assert "14" in chat_data["answer"]
            assert len(chat_data["citations"]) >= 1
            assert any(c["doc_id"] == acme_doc_id for c in chat_data["citations"])

            # Unanswerable query abstains cleanly.
            abstain_resp = await client.post(
                "/chat",
                headers={"X-Tenant-ID": "acme"},
                json={
                    "query": "What is Northwind's interplanetary Mars rover shipping surcharge in 2099?",
                    "session_id": session_id,
                    "stream": False,
                },
            )
            assert abstain_resp.status_code == 200
            abstain_data = abstain_resp.json()
            assert abstain_data["abstained"] is True
            assert abstain_data["citations"] == []

            # Follow-up constraint/goal turn and C4 tenant isolation on /sessions/{session_id}.
            followup_resp = await client.post(
                "/chat",
                headers={"X-Tenant-ID": "acme"},
                json={
                    "query": (
                        "Important constraint for my account: always apply enterprise SLA credit "
                        "priority for order ORD-1001. What does the refund window allow?"
                    ),
                    "session_id": session_id,
                    "stream": False,
                },
            )
            assert followup_resp.status_code == 200
            followup_data = followup_resp.json()
            assert "user_pinned" in followup_data
            assert isinstance(followup_data["user_pinned"], bool)
            assert followup_data["answer"].strip()

            acme_history = await client.get(
                f"/sessions/{session_id}",
                headers={"X-Tenant-ID": "acme"},
            )
            assert acme_history.status_code == 200
            acme_history_data = acme_history.json()
            assert acme_history_data["tenant_id"] == "acme"
            assert len(acme_history_data["messages"]) >= 4
            assert all(
                "pinned" in msg and isinstance(msg["pinned"], bool)
                for msg in acme_history_data["messages"]
            )

            globex_history = await client.get(
                f"/sessions/{session_id}",
                headers={"X-Tenant-ID": "globex"},
            )
            assert globex_history.status_code == 200
            assert globex_history.json()["tenant_id"] == "globex"
            assert globex_history.json()["messages"] == []

            # Live SSE streaming chat.
            async with client.stream(
                "POST",
                "/chat",
                headers={"X-Tenant-ID": "acme"},
                json={
                    "query": "What is Acme's refund window in days?",
                    "session_id": sse_session_id,
                    "stream": True,
                },
            ) as sse_resp:
                assert sse_resp.status_code == 200
                assert "text/event-stream" in sse_resp.headers["content-type"]
                sse_lines = [line async for line in sse_resp.aiter_lines()]

            parsed_events: list[Any] = list(parse_sse_lines(sse_lines))
            event_names = [
                ev[0]
                if isinstance(ev, tuple)
                else (ev.get("event") if isinstance(ev, dict) else ev.event)
                for ev in parsed_events
            ]
            assert "token" in event_names
            assert "citation" not in event_names
            assert "done" in event_names

            done_payloads: list[dict[str, Any]] = []
            for ev in parsed_events:
                if isinstance(ev, tuple):
                    ev_name, ev_data = str(ev[0]), ev[1]
                elif isinstance(ev, dict):
                    ev_name, ev_data = str(ev.get("event", "")), ev.get("data", {})
                else:
                    ev_name, ev_data = str(getattr(ev, "event", "")), getattr(ev, "data", {})
                if ev_name == "done":
                    assert isinstance(ev_data, dict)
                    done_payloads.append(ev_data)

            assert len(done_payloads) == 1
            done_data = done_payloads[0]
            assert done_data["abstained"] is False
            assert isinstance(done_data["citations"], list)
            assert len(done_data["citations"]) >= 1
            assert any(
                c.get("chunk_id") and c.get("doc_id") == acme_doc_id for c in done_data["citations"]
            )
    finally:
        monkeypatch.delenv("INGEST_KB_ROOT", raising=False)
        monkeypatch.delenv("INGEST_ADMIN_API_KEY", raising=False)
        reset_settings()
        conn_dsn = database_url.replace("postgresql+psycopg://", "postgresql://")
        async with await psycopg.AsyncConnection.connect(conn_dsn) as conn:
            await conn.execute(
                "DELETE FROM kb_chunks WHERE doc_id LIKE %s",
                (f"%-{run_tag}",),
            )
            await conn.execute(
                "DELETE FROM kb_documents WHERE doc_id LIKE %s",
                (f"%-{run_tag}",),
            )
            await conn.execute(
                "DELETE FROM chat_messages WHERE session_id LIKE %s",
                (f"%-{run_tag}",),
            )
            await conn.execute(
                "DELETE FROM chat_sessions WHERE session_id LIKE %s",
                (f"%-{run_tag}",),
            )
            await conn.commit()
