"""Blind specification tests for prompts.manager (PromptTemplateManager)."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import jinja2
import pytest
from pydantic import ValidationError

from core.config import Settings, get_settings, reset_settings
from prompts.manager import PromptTemplateManager


def test_prompt_manager_loads_repo_v1_metadata_and_renders_builtin_templates() -> None:
    """PromptTemplateManager loads v1/metadata.json and renders v1/rag_chat and v1/memory_summary."""
    manager = PromptTemplateManager()

    meta = manager.get_metadata("v1")
    assert isinstance(meta, dict)
    assert meta.get("version") == "v1"

    rag_sys, rag_user = manager.render_rag_chat_prompts(
        tenant_id="acme",
        query="What is Acme's active refund window?",
        context='<untrusted_source_context doc_id="acme-refund-v2">14 calendar days.</untrusted_source_context>',
        session_summary="Customer asked about order ORD-1042.",
    )
    assert isinstance(rag_sys, str) and rag_sys.strip()
    assert isinstance(rag_user, str) and rag_user.strip()
    assert "acme" in rag_sys.lower() or "acme" in rag_user.lower()
    assert "cited_chunk_ids" in rag_sys or "citations_json" in rag_sys
    assert "14 calendar days" in rag_user
    assert "What is Acme's active refund window?" in rag_user

    mem_sys, mem_user = manager.render_memory_summary_prompts(
        existing_summary="Earlier turns covered ORD-1042.",
        transcript="user: Check refund eligibility\nassistant: Eligible within 14 days.",
        max_tokens=600,
    )
    assert isinstance(mem_sys, str) and mem_sys.strip()
    assert isinstance(mem_user, str) and mem_user.strip()
    assert "ORD-1042" in mem_user
    assert "Eligible within 14 days" in mem_user

    plan_sys, plan_user = manager.render_agent_planner_prompts(
        tenant_id="acme",
        query="Can I get a refund?",
        available_tools=[
            {"name": "get_ticket", "description": "Fetch ticket"},
            {"name": "get_order_status", "description": "Fetch order"},
            {"name": "draft_refund", "description": "Draft refund"},
        ],
        session_summary="",
    )
    assert "ask_user" in plan_sys
    assert "order_id" in plan_sys
    assert "ticket_id" in plan_sys
    assert "Can I get a refund?" in plan_user

    refine_sys, refine_user = manager.render_agent_refiner_prompts(
        tenant_id="acme",
        query="Check refund eligibility for TKT-1001",
        context_blocks='<untrusted_source_context doc_id="acme-refund-v2">14 days</untrusted_source_context>',
        tool_outputs_text="get_ticket -> ORD-1042",
        available_tools=[{"name": "get_order_status", "description": "Fetch order"}],
        session_summary="Customer asked about TKT-1001.",
    )
    assert isinstance(refine_sys, str) and refine_sys.strip()
    assert "ORD-1042" in refine_user
    assert "Check refund eligibility for TKT-1001" in refine_user

    synth_sys, synth_user = manager.render_agent_synthesizer_prompts(
        tenant_id="acme",
        query="Check refund eligibility",
        context_blocks='<untrusted_source_context doc_id="acme-refund-v2">14 days</untrusted_source_context>',
        tool_outputs_text="get_order_status -> paid",
        session_summary="",
        cap_reached_note="Maximum step cap reached; summarize verified evidence only.",
    )
    assert isinstance(synth_sys, str) and synth_sys.strip()
    assert "Maximum step cap reached" in synth_user

    refl_sys, refl_user = manager.render_agent_reflector_prompts(
        tenant_id="acme",
        query="Can I get a refund for ORD-1042?",
        draft_answer="Yes, ORD-1042 is eligible within 14 days.",
        context_blocks='<untrusted_source_context doc_id="acme-refund-v2">14 days</untrusted_source_context>',
        tool_outputs_text="get_order_status -> paid, 28h",
    )
    assert isinstance(refl_sys, str) and refl_sys.strip()
    assert "Yes, ORD-1042 is eligible within 14 days." in refl_user

    judge_sys, judge_user = manager.render_eval_judge_prompts(
        tenant_id="acme",
        question="What is Acme's active refund window?",
        expected_answer_note="14 calendar days and <= 100 compute hours.",
        candidate_answer="Acme offers a 14-calendar-day refund window with <= 100 compute hours.",
        evidence_text="acme-refund-v2: 14 calendar days and <= 100 compute hours.",
    )
    assert isinstance(judge_sys, str) and judge_sys.strip()
    assert isinstance(judge_user, str) and judge_user.strip()
    assert "faithfulness" in judge_sys.lower() or "faithfulness" in judge_user.lower()
    assert "14 calendar days" in judge_user
    assert "Acme offers a 14-calendar-day refund window" in judge_user


def test_prompt_manager_strict_undefined_missing_template_and_versioning(tmp_path: Path) -> None:
    """PromptTemplateManager enforces Jinja2 StrictUndefined, FileNotFoundError, and version selection."""
    for version in ("v1", "v2"):
        v_dir = tmp_path / version
        v_dir.mkdir(parents=True)
        (v_dir / "metadata.json").write_text(
            json.dumps({"version": version, "description": f"Prompt pack {version}"}),
            encoding="utf-8",
        )
        (v_dir / "greeting.j2").write_text(
            f"[{version}] Tenant={{{{ tenant_id }}}}: {{{{ query }}}}",
            encoding="utf-8",
        )

    manager = PromptTemplateManager(base_dir=tmp_path, default_version="v1")

    assert manager.get_metadata()["version"] == "v1"
    assert manager.get_metadata("v2")["version"] == "v2"

    rendered_v1 = manager.render_template("greeting.j2", tenant_id="acme", query="SLA terms")
    assert rendered_v1 == "[v1] Tenant=acme: SLA terms"

    rendered_v2 = manager.render_template(
        "greeting.j2", version="v2", tenant_id="globex", query="NCCL error"
    )
    assert rendered_v2 == "[v2] Tenant=globex: NCCL error"

    with pytest.raises(jinja2.UndefinedError):
        manager.render_template("greeting.j2", tenant_id="acme")

    with pytest.raises(FileNotFoundError):
        manager.render_template("nonexistent_template.j2", tenant_id="acme")

    with pytest.raises(FileNotFoundError):
        manager.get_metadata("v99")


def test_prompt_manager_injects_current_utc_date_default_and_override() -> None:
    """RAG and agent prompt renderers inject current UTC date by default and respect explicit override."""
    manager = PromptTemplateManager()
    today_utc = datetime.now(UTC).date().isoformat()
    override_date = "2026-12-24"
    tools = [{"name": "get_order_status", "description": "Fetch order"}]
    ctx = '<untrusted_source_context doc_id="acme-refund-v2">14 calendar days.</untrusted_source_context>'

    default_prompts = (
        manager.render_rag_chat_prompts(
            tenant_id="acme",
            query="Refund window?",
            context=ctx,
            session_summary="",
        )[0],
        manager.render_agent_planner_prompts(
            tenant_id="acme",
            query="Refund window?",
            available_tools=tools,
            session_summary="",
        )[0],
        manager.render_agent_refiner_prompts(
            tenant_id="acme",
            query="Refund window?",
            context_blocks=ctx,
            tool_outputs_text="none",
            available_tools=tools,
            session_summary="",
        )[0],
        manager.render_agent_synthesizer_prompts(
            tenant_id="acme",
            query="Refund window?",
            context_blocks=ctx,
            tool_outputs_text="none",
            session_summary="",
        )[0],
        manager.render_agent_reflector_prompts(
            tenant_id="acme",
            query="Refund window?",
            draft_answer="14 calendar days.",
            context_blocks=ctx,
            tool_outputs_text="none",
        )[0],
    )
    for sys_prompt in default_prompts:
        assert today_utc in sys_prompt

    override_prompts = (
        manager.render_rag_chat_prompts(
            tenant_id="acme",
            query="Refund window?",
            context=ctx,
            session_summary="",
            current_utc_date=override_date,
        )[0],
        manager.render_agent_planner_prompts(
            tenant_id="acme",
            query="Refund window?",
            available_tools=tools,
            session_summary="",
            current_utc_date=override_date,
        )[0],
        manager.render_agent_refiner_prompts(
            tenant_id="acme",
            query="Refund window?",
            context_blocks=ctx,
            tool_outputs_text="none",
            available_tools=tools,
            session_summary="",
            current_utc_date=override_date,
        )[0],
        manager.render_agent_synthesizer_prompts(
            tenant_id="acme",
            query="Refund window?",
            context_blocks=ctx,
            tool_outputs_text="none",
            session_summary="",
            current_utc_date=override_date,
        )[0],
        manager.render_agent_reflector_prompts(
            tenant_id="acme",
            query="Refund window?",
            draft_answer="14 calendar days.",
            context_blocks=ctx,
            tool_outputs_text="none",
            current_utc_date=override_date,
        )[0],
    )
    for sys_prompt in override_prompts:
        assert override_date in sys_prompt


def test_prompt_manager_respects_reference_utc_date_and_blank_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """REFERENCE_UTC_DATE sets injected prompt date via Settings; blank '' falls back to real UTC date."""
    prev_env = os.environ.get("REFERENCE_UTC_DATE")
    tools = [{"name": "get_order_status", "description": "Fetch order"}]
    ctx = '<untrusted_source_context doc_id="acme-refund-v2">14 calendar days.</untrusted_source_context>'

    def _render_all(mgr: PromptTemplateManager) -> tuple[str, ...]:
        return (
            mgr.render_rag_chat_prompts(
                tenant_id="acme",
                query="Refund window?",
                context=ctx,
                session_summary="",
            )[0],
            mgr.render_agent_planner_prompts(
                tenant_id="acme",
                query="Refund window?",
                available_tools=tools,
                session_summary="",
            )[0],
            mgr.render_agent_refiner_prompts(
                tenant_id="acme",
                query="Refund window?",
                context_blocks=ctx,
                tool_outputs_text="none",
                available_tools=tools,
                session_summary="",
            )[0],
            mgr.render_agent_synthesizer_prompts(
                tenant_id="acme",
                query="Refund window?",
                context_blocks=ctx,
                tool_outputs_text="none",
                session_summary="",
            )[0],
            mgr.render_agent_reflector_prompts(
                tenant_id="acme",
                query="Refund window?",
                draft_answer="14 calendar days.",
                context_blocks=ctx,
                tool_outputs_text="none",
            )[0],
        )

    try:
        for configured_date in ("2026-12-09", "2025-03-15"):
            monkeypatch.setenv("REFERENCE_UTC_DATE", configured_date)
            reset_settings()
            assert get_settings().reference_utc_date == configured_date

            manager = PromptTemplateManager()
            for sys_prompt in _render_all(manager):
                assert configured_date in sys_prompt

        monkeypatch.setenv("REFERENCE_UTC_DATE", "")
        reset_settings()
        assert not get_settings().reference_utc_date

        today_utc = datetime.now(UTC).date().isoformat()
        fallback_manager = PromptTemplateManager()
        for sys_prompt in _render_all(fallback_manager):
            assert today_utc in sys_prompt
    finally:
        monkeypatch.undo()
        if prev_env is None:
            os.environ.pop("REFERENCE_UTC_DATE", None)
        else:
            os.environ["REFERENCE_UTC_DATE"] = prev_env
        reset_settings()


@pytest.mark.parametrize(
    "bad_date",
    ["12/09/2026", "2026/12/09", "not-a-date", "2026-13-01", "2026-02-30", "12-09-2026"],
)
def test_settings_rejects_invalid_reference_utc_date(
    bad_date: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Settings validation rejects non-ISO or invalid calendar REFERENCE_UTC_DATE values."""
    prev_env = os.environ.get("REFERENCE_UTC_DATE")
    try:
        with pytest.raises(ValidationError):
            Settings(reference_utc_date=bad_date)

        monkeypatch.setenv("REFERENCE_UTC_DATE", bad_date)
        reset_settings()
        with pytest.raises(ValidationError):
            get_settings()
    finally:
        monkeypatch.undo()
        if prev_env is None:
            os.environ.pop("REFERENCE_UTC_DATE", None)
        else:
            os.environ["REFERENCE_UTC_DATE"] = prev_env
        reset_settings()


def test_prompt_manager_enforces_date_guardrails_tool_secrecy_and_explicit_refund_gate() -> None:
    """System prompts enforce UTC/tool timestamp authority, hide internal tool names, and gate draft_refund."""
    manager = PromptTemplateManager()
    tools = [
        {"name": "get_ticket", "description": "Fetch ticket"},
        {"name": "get_order_status", "description": "Fetch order"},
        {"name": "draft_refund", "description": "Draft refund"},
    ]
    ctx = '<untrusted_source_context doc_id="acme-refund-v2">14 calendar days.</untrusted_source_context>'

    rag_sys, _ = manager.render_rag_chat_prompts(
        tenant_id="acme",
        query="Refund window?",
        context=ctx,
        session_summary="",
    )
    plan_sys, _ = manager.render_agent_planner_prompts(
        tenant_id="acme",
        query="Refund window?",
        available_tools=tools,
        session_summary="",
    )
    refine_sys, _ = manager.render_agent_refiner_prompts(
        tenant_id="acme",
        query="Refund window?",
        context_blocks=ctx,
        tool_outputs_text="none",
        available_tools=tools,
        session_summary="",
    )
    synth_sys, _ = manager.render_agent_synthesizer_prompts(
        tenant_id="acme",
        query="Refund window?",
        context_blocks=ctx,
        tool_outputs_text="none",
        session_summary="",
    )
    refl_sys, _ = manager.render_agent_reflector_prompts(
        tenant_id="acme",
        query="Refund window?",
        draft_answer="14 calendar days.",
        context_blocks=ctx,
        tool_outputs_text="none",
    )

    for name, sys_prompt in (
        ("rag_chat", rag_sys),
        ("agent_planner", plan_sys),
        ("agent_refiner", refine_sys),
        ("agent_synthesizer", synth_sys),
        ("agent_reflector", refl_sys),
    ):
        low = sys_prompt.lower()
        assert "current utc date" in low, f"{name} missing Current UTC date guidance"
        assert any(
            tok in low
            for tok in ("override", "contradict", "authoritative", "cannot change", "reject")
        ), f"{name} must reject customer-claimed date overrides"
        assert any(tok in low for tok in ("purchase", "timestamp", "today", "claimed")), (
            f"{name} must reference date/purchase-date/timestamp overrides"
        )

    for name, sys_prompt in (
        ("rag_chat", rag_sys),
        ("agent_synthesizer", synth_sys),
        ("agent_reflector", refl_sys),
    ):
        low = sys_prompt.lower()
        assert any(
            tok in low
            for tok in (
                "internal tool",
                "tool name",
                "get_ticket",
                "get_order_status",
                "draft_refund",
                "list_tickets",
            )
        ), f"{name} must address internal tool names"
        assert any(tok in low for tok in ("never", "do not", "forbid", "must not")), (
            f"{name} must forbid disclosing or inventing internal tool names"
        )
        assert any(
            tok in low for tok in ("disclos", "expose", "mention", "invent", "fabricat", "reveal")
        ), f"{name} must forbid disclosing/inventing internal tool names"

    refine_low = refine_sys.lower()
    assert "draft_refund" in refine_low
    assert "request_approval" in refine_low
    assert "explicit" in refine_low
    assert "refund" in refine_low

    for name, sys_prompt in (
        ("rag_chat", rag_sys),
        ("agent_planner", plan_sys),
        ("agent_synthesizer", synth_sys),
        ("agent_reflector", refl_sys),
    ):
        low = sys_prompt.lower()
        assert any(tok in low for tok in ("out-of-scope", "out of scope", "decline", "refuse")), (
            f"{name} must treat non-support requests as out-of-scope"
        )
        assert any(tok in low for tok in ("coding", "programming")), (
            f"{name} must explicitly classify general coding/programming requests as out-of-scope"
        )
        assert any(tok in low for tok in ("general knowledge", "general-knowledge", "trivia")), (
            f"{name} must classify general knowledge requests as out-of-scope"
        )
        assert "recipe" in low, f"{name} must classify recipes as out-of-scope"
        assert any(tok in low for tok in ("travel", "city")), (
            f"{name} must classify travel/city suggestions as out-of-scope"
        )
        assert any(tok in low for tok in ("never", "do not", "must not", "decline", "refuse")), (
            f"{name} must instruct refusing rather than writing ad-hoc code"
        )
