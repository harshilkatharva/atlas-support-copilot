"""Versioned Jinja2 prompt template loader and renderer."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import jinja2

from core.config import get_settings

_DEFAULT_PROMPTS_DIR = Path(__file__).resolve().parent


class PromptTemplateManager:
    """Loads and renders versioned Jinja2 prompt templates with StrictUndefined checks."""

    def __init__(
        self,
        base_dir: Path | str | None = None,
        default_version: str | None = None,
        *,
        prompts_dir: Path | str | None = None,
    ) -> None:
        settings = get_settings()
        resolved_dir = base_dir if base_dir is not None else prompts_dir
        self.base_dir = Path(resolved_dir) if resolved_dir is not None else _DEFAULT_PROMPTS_DIR
        self.prompts_dir = self.base_dir
        self.default_version = str(default_version or settings.prompt_version).strip()
        if not self.default_version:
            raise ValueError("default_version cannot be empty.")

        self.env = jinja2.Environment(
            loader=jinja2.FileSystemLoader(str(self.base_dir)),
            undefined=jinja2.StrictUndefined,
            trim_blocks=True,
            lstrip_blocks=True,
            autoescape=False,
        )

    def _resolve_version(self, version: str | None) -> str:
        resolved = (version or self.default_version).strip()
        if not resolved:
            raise ValueError("Prompt version cannot be empty.")
        return resolved

    def get_metadata(self, version: str | None = None) -> dict[str, Any]:
        """Load and return metadata.json for the requested prompt version."""
        ver = self._resolve_version(version)
        meta_path = self.base_dir / ver / "metadata.json"
        if not meta_path.exists():
            raise FileNotFoundError(f"Prompt metadata file not found: {meta_path}")
        raw = json.loads(meta_path.read_text(encoding="utf-8"))
        return dict(raw) if isinstance(raw, dict) else {}

    def render_template(
        self,
        relative_path: str,
        version: str | None = None,
        **context: Any,
    ) -> str:
        """Render a versioned Jinja2 template using StrictUndefined variable validation."""
        ver = self._resolve_version(version)
        clean_rel = relative_path.lstrip("/")
        template_name = f"{ver}/{clean_rel}"
        try:
            template = self.env.get_template(template_name)
        except jinja2.TemplateNotFound as err:
            raise FileNotFoundError(f"Prompt template not found: {template_name}") from err
        render_context = dict(context)
        render_context.setdefault("current_utc_date", self._resolve_utc_date(None))
        return template.render(**render_context).strip()

    @staticmethod
    def _resolve_utc_date(current_utc_date: str | None) -> str:
        clean = (current_utc_date or "").strip()
        if clean:
            return clean
        configured = (get_settings().reference_utc_date or "").strip()
        return configured or datetime.now(UTC).date().isoformat()

    def render_rag_chat_prompts(
        self,
        *,
        tenant_id: str,
        query: str,
        context: str | None = None,
        context_blocks: str | None = None,
        session_summary: str = "",
        structured_output: bool = True,
        current_utc_date: str | None = None,
        version: str | None = None,
    ) -> tuple[str, str]:
        """Render and return `(system_prompt, user_prompt)` for grounded RAG chat."""
        resolved_context = context if context is not None else (context_blocks or "")
        system_content = self.render_template(
            "rag_chat/system.jinja2",
            version=version,
            tenant_id=tenant_id,
            structured_output=structured_output,
            current_utc_date=self._resolve_utc_date(current_utc_date),
        )
        user_content = self.render_template(
            "rag_chat/user.jinja2",
            version=version,
            query=query,
            context_blocks=resolved_context,
            session_summary=session_summary.strip(),
        )
        return system_content, user_content

    def render_memory_summary_prompts(
        self,
        *,
        existing_summary: str = "",
        transcript: str | None = None,
        dropped_messages: list[Any] | None = None,
        dropped_turns: list[Any] | None = None,
        max_tokens: int = 600,
        version: str | None = None,
    ) -> tuple[str, str]:
        """Render and return `(system_prompt, user_prompt)` for session memory compaction."""
        items = dropped_messages if dropped_messages is not None else (dropped_turns or [])
        normalized_turns: list[dict[str, str]] = []
        for item in items:
            role = getattr(item, "role", None) or (
                item.get("role") if isinstance(item, dict) else "user"
            )
            content = getattr(item, "content", None) or (
                item.get("content") if isinstance(item, dict) else str(item)
            )
            normalized_turns.append({"role": str(role), "content": str(content)})

        system_content = self.render_template(
            "memory_summary/system.jinja2",
            version=version,
            max_tokens=max_tokens,
        )
        user_content = self.render_template(
            "memory_summary/user.jinja2",
            version=version,
            existing_summary=existing_summary.strip(),
            transcript=(transcript or "").strip(),
            dropped_turns=normalized_turns,
            max_tokens=max_tokens,
        )
        return system_content, user_content

    @staticmethod
    def _normalize_tools(available_tools: list[Any]) -> list[dict[str, str]]:
        normalized: list[dict[str, str]] = []
        for tool in available_tools:
            if isinstance(tool, dict):
                normalized.append(
                    {
                        "name": str(tool.get("name", "")),
                        "description": str(tool.get("description", "")),
                        "input_schema": json.dumps(tool.get("input_schema", {}), sort_keys=True),
                    }
                )
            else:
                schema = getattr(tool, "input_schema", {})
                normalized.append(
                    {
                        "name": str(getattr(tool, "name", "")),
                        "description": str(getattr(tool, "description", "")),
                        "input_schema": json.dumps(schema, sort_keys=True),
                    }
                )
        return normalized

    def render_agent_planner_prompts(
        self,
        *,
        tenant_id: str,
        query: str,
        available_tools: list[Any],
        session_summary: str = "",
        current_utc_date: str | None = None,
        version: str | None = None,
    ) -> tuple[str, str]:
        """Render and return `(system_prompt, user_prompt)` for inspectable agent planning."""
        normalized_tools = self._normalize_tools(available_tools)
        system_content = self.render_template(
            "agent_planner/system.jinja2",
            version=version,
            tenant_id=tenant_id,
            available_tools=normalized_tools,
            current_utc_date=self._resolve_utc_date(current_utc_date),
        )
        user_content = self.render_template(
            "agent_planner/user.jinja2",
            version=version,
            tenant_id=tenant_id,
            query=query,
            session_summary=session_summary.strip(),
        )
        return system_content, user_content

    def render_agent_refiner_prompts(
        self,
        *,
        tenant_id: str,
        query: str,
        context_blocks: str = "",
        tool_outputs_text: str = "",
        available_tools: list[Any] | None = None,
        session_summary: str = "",
        current_utc_date: str | None = None,
        version: str | None = None,
    ) -> tuple[str, str]:
        """Render and return `(system_prompt, user_prompt)` for observation-driven step refinement."""
        normalized_tools = self._normalize_tools(available_tools or [])
        system_content = self.render_template(
            "agent_refiner/system.jinja2",
            version=version,
            tenant_id=tenant_id,
            available_tools=normalized_tools,
            current_utc_date=self._resolve_utc_date(current_utc_date),
        )
        user_content = self.render_template(
            "agent_refiner/user.jinja2",
            version=version,
            query=query,
            context_blocks=context_blocks,
            tool_outputs_text=tool_outputs_text,
            session_summary=session_summary.strip(),
        )
        return system_content, user_content

    def render_agent_synthesizer_prompts(
        self,
        *,
        tenant_id: str,
        query: str,
        context_blocks: str = "",
        tool_outputs_text: str = "",
        session_summary: str = "",
        cap_reached_note: str = "",
        approval_pending_note: str = "",
        current_utc_date: str | None = None,
        version: str | None = None,
    ) -> tuple[str, str]:
        """Render and return `(system_prompt, user_prompt)` for final agent answer synthesis."""
        system_content = self.render_template(
            "agent_synthesizer/system.jinja2",
            version=version,
            tenant_id=tenant_id,
            current_utc_date=self._resolve_utc_date(current_utc_date),
        )
        user_content = self.render_template(
            "agent_synthesizer/user.jinja2",
            version=version,
            query=query,
            context_blocks=context_blocks,
            tool_outputs_text=tool_outputs_text,
            session_summary=session_summary.strip(),
            cap_reached_note=cap_reached_note.strip(),
            approval_pending_note=approval_pending_note.strip(),
        )
        return system_content, user_content

    def render_agent_reflector_prompts(
        self,
        *,
        tenant_id: str,
        query: str,
        draft_answer: str,
        context_blocks: str = "",
        tool_outputs_text: str = "",
        session_summary: str = "",
        approval_pending_note: str = "",
        current_utc_date: str | None = None,
        version: str | None = None,
    ) -> tuple[str, str]:
        """Render and return `(system_prompt, user_prompt)` for bounded evidence reflection."""
        system_content = self.render_template(
            "agent_reflector/system.jinja2",
            version=version,
            tenant_id=tenant_id,
            current_utc_date=self._resolve_utc_date(current_utc_date),
        )
        user_content = self.render_template(
            "agent_reflector/user.jinja2",
            version=version,
            query=query,
            draft_answer=draft_answer,
            context_blocks=context_blocks,
            tool_outputs_text=tool_outputs_text,
            session_summary=session_summary.strip(),
            approval_pending_note=approval_pending_note.strip(),
        )
        return system_content, user_content

    def render_eval_judge_prompts(
        self,
        *,
        tenant_id: str,
        question: str,
        expected_answer_note: str,
        candidate_answer: str,
        evidence_text: str = "",
        version: str | None = None,
    ) -> tuple[str, str]:
        """Render and return `(system_prompt, user_prompt)` for evaluation judging."""
        system_content = self.render_template(
            "eval_judge/system.jinja2",
            version=version,
            tenant_id=tenant_id,
        )
        user_content = self.render_template(
            "eval_judge/user.jinja2",
            version=version,
            question=question,
            expected_answer_note=expected_answer_note,
            candidate_answer=candidate_answer,
            evidence_text=evidence_text,
        )
        return system_content, user_content


__all__ = ["PromptTemplateManager"]
