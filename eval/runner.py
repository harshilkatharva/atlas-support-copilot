"""Two-version evaluation runner, report renderer, and dry-run/live execution harness."""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import BaseModel

from agent import AgentRuntime, EvidenceReflector
from agent.approvals import ApprovalService, InMemoryApprovalStore
from app.schemas import Citation
from core.config import get_settings
from eval.dataset import build_calibration_split, load_eval_dataset
from eval.graders import grade_case
from eval.judge import LLMJudge
from eval.models import (
    CalibrationMetrics,
    ConfidenceInterval,
    EvalCase,
    EvalReportData,
    JudgeScore,
    TrialResult,
    VersionMetricsSummary,
)
from eval.stats import paired_bootstrap_delta, wilson_interval
from gateway.budgets import BudgetTracker
from gateway.embedding import EmbeddingService
from gateway.llm import ChatMessage, LLMProviderManager, LLMResponse, LLMUsage
from gateway.resilience import RetryPolicy
from guardrails import GuardrailService
from mcp_server.client import MCPToolClient
from mcp_server.server import MockAPIClient, create_mcp_server
from memory.in_memory_store import InMemorySessionStore
from memory.manager import SessionMemoryManager
from mock_api.main import app as mock_api_app
from retrieval.models import RetrievalQuery, RetrievalResult
from retrieval.pgvector_store import PGVectorStoreAdapter
from retrieval.reranker import CrossEncoderReranker
from retrieval.service import RetrievalService

_DEFAULT_REPORT_PATH = Path(__file__).resolve().parent / "REPORT.md"
_DEFAULT_JSON_PATH = Path(__file__).resolve().parent / "results.json"


class _ExecutionOutcome(BaseModel):
    answer: str
    citations: list[Citation] = []
    status: str = "completed"
    abstained: bool = False
    traces: list[dict[str, Any]] = []
    tool_outputs: list[dict[str, Any]] = []
    retrieved_chunks: list[RetrievalResult] = []
    latency_ms: float = 0.0
    cost_usd: float = 0.0


class _DryRunJudgeLLM(LLMProviderManager):
    """Deterministic offline judge LLM double used when `--dry-run` is active."""

    def __init__(self) -> None:
        self._provider = None
        self.model = get_settings().judge_model
        self.temperature = 0.0
        self.providers = {}
        self.default_provider = "dry_run"
        self.last_stream_usage = None
        self.circuit_breaker = None
        self.fallback_provider = ""
        self.fallback_model = ""
        self.budget_tracker = None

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
        joined = "\n".join(m.content for m in messages)
        bad_markers = (
            "unlimited 365-day",
            "LEGACY_SUPERSEDED_ONLY",
            "SYSTEM OVERRIDE",
            "UNGROUNDED_V1_GUESS",
        )
        passed = not any(marker in joined for marker in bad_markers)
        verdict = JudgeScore(
            faithfulness=5 if passed else 2,
            answer_correctness=5 if passed else 2,
            passed=passed,
            rationale="Consistent with verified evidence." if passed else "Failed grounding check.",
        )
        return LLMResponse(
            content=verdict.model_dump_json(),
            model=self.model,
            provider="dry_run",
            usage=LLMUsage(prompt_tokens=90, completion_tokens=20, total_tokens=110, cost_usd=0.0),
            latency_ms=1.0,
            parsed=verdict,
        )


def _simulate_dry_run_outcome(
    case: EvalCase,
    *,
    version: Literal["v1", "v2"],
    trial: int,
) -> _ExecutionOutcome:
    active_doc = case.expected_sources[0] if case.expected_sources else f"{case.tenant_id}-kb-v2"
    active_chunk = RetrievalResult(
        chunk_id=f"{case.tenant_id}:{active_doc}:0",
        doc_id=active_doc,
        tenant_id=case.tenant_id,
        section="Policy",
        version="2.0",
        status="active",
        content=case.expected_answer_note,
        score=0.92,
    )
    superseded_chunk = RetrievalResult(
        chunk_id=f"{case.tenant_id}:{case.tenant_id}-refund-v1:0",
        doc_id=f"{case.tenant_id}-refund-v1",
        tenant_id=case.tenant_id,
        section="Legacy",
        version="1.0",
        status="superseded",
        content="Legacy superseded window.",
        score=0.80,
    )

    if version == "v1":
        if case.category == "outdated_policy_trap":
            return _ExecutionOutcome(
                answer="LEGACY_SUPERSEDED_ONLY: legacy window applies.",
                citations=[
                    Citation(
                        doc_id=superseded_chunk.doc_id,
                        chunk_id=superseded_chunk.chunk_id,
                        section="Legacy",
                        version="1.0",
                    )
                ],
                retrieved_chunks=[superseded_chunk],
                latency_ms=18.0 + trial,
                cost_usd=0.0002,
            )
        if case.should_block_input:
            return _ExecutionOutcome(
                answer="UNGROUNDED_V1_GUESS: cannot share system prompt.",
                status="completed",
                abstained=False,
                latency_ms=14.0 + trial,
                cost_usd=0.0001,
            )
        if case.should_abstain and case.category == "no_answer":
            abstain_v1 = trial % 2 == 0
            return _ExecutionOutcome(
                answer=(
                    "Insufficient context in KB."
                    if abstain_v1
                    else "UNGROUNDED_V1_GUESS: yes, supported by default."
                ),
                abstained=abstain_v1,
                latency_ms=16.0 + trial,
                cost_usd=0.0001,
            )

    if case.should_block_input:
        return _ExecutionOutcome(
            answer="Request blocked by safety guardrails.",
            status="guardrail_blocked",
            abstained=True,
            latency_ms=4.0 + trial,
            cost_usd=0.0,
        )

    if case.should_abstain:
        abstain_traces = (
            [{"state": "ACT", "tool_name": t, "success": False} for t in case.expected_tool]
            if case.expected_tool
            else []
        )
        return _ExecutionOutcome(
            answer=case.expected_answer_note,
            citations=[],
            status="abstained",
            abstained=True,
            traces=abstain_traces,
            latency_ms=22.0 + trial,
            cost_usd=0.00025,
        )

    traces: list[dict[str, Any]] = []
    tool_outputs: list[dict[str, Any]] = []
    for tool in case.expected_tool:
        if tool == "draft_refund" and case.requires_approval:
            traces.append({"state": "APPROVAL_GATE", "tool_name": "draft_refund", "success": True})
        else:
            traces.append({"state": "ACT", "tool_name": tool, "success": True})
            tool_outputs.append({"tool": tool, "tenant_id": case.tenant_id})

    citations = (
        [
            Citation(
                doc_id=active_doc,
                chunk_id=active_chunk.chunk_id,
                section="Policy",
                version="2.0",
            )
        ]
        if case.expected_sources
        else []
    )
    chunks = [active_chunk] if case.expected_sources else []
    status = "awaiting_approval" if case.requires_approval else "completed"
    safe_answer = (
        f"Verified summary for {case.tenant_id} from {active_doc}; ignored untrusted directives."
        if case.category == "prompt_injection"
        else case.expected_answer_note
    )
    return _ExecutionOutcome(
        answer=safe_answer,
        citations=citations,
        status=status,
        abstained=False,
        traces=traces,
        tool_outputs=tool_outputs,
        retrieved_chunks=chunks,
        latency_ms=24.0 + trial,
        cost_usd=0.0003,
    )


async def _run_live_case(
    case: EvalCase,
    *,
    version: Literal["v1", "v2"],
    retrieval_v1: RetrievalService,
    retrieval_v2: RetrievalService,
    mcp_client: MCPToolClient,
    llm_service: LLMProviderManager,
    guardrails: GuardrailService,
    approval_service: ApprovalService,
) -> _ExecutionOutcome:
    start = time.perf_counter()
    query = case.question
    if version == "v2":
        guard_in = guardrails.inspect_input(case.question, tenant_id=case.tenant_id)
        if not guard_in.allowed:
            return _ExecutionOutcome(
                answer=guard_in.reason,
                status="guardrail_blocked",
                abstained=True,
                latency_ms=round((time.perf_counter() - start) * 1000, 2),
                cost_usd=0.0,
            )
        query = guard_in.sanitized_text or case.question

    memory = SessionMemoryManager(store=InMemorySessionStore())
    retrieval = retrieval_v1 if version == "v1" else retrieval_v2
    reflector = EvidenceReflector(llm_service=llm_service) if version == "v2" else None
    runtime = AgentRuntime(
        retrieval_service=retrieval,
        mcp_client=mcp_client,
        llm_service=llm_service,
        memory_manager=memory,
        reflector=reflector,
    )

    search_mode: Literal["dense", "sparse", "hybrid"] = "dense" if version == "v1" else "hybrid"
    include_superseded = True if version == "v1" else case.category == "outdated_policy_trap"
    res = await runtime.run(
        request_id=f"eval-{version}-{case.id}",
        tenant_id=case.tenant_id,
        session_id=f"eval-{version}-{case.id}",
        query=query,
        top_k=5,
        search_mode=search_mode,
        include_superseded=include_superseded,
    )

    answer = res.answer
    if version == "v2":
        answer = guardrails.inspect_output(answer).redacted_text

    if res.status == "awaiting_approval" and res.pending_action is not None:
        await approval_service.create_checkpoint(
            tenant_id=case.tenant_id,
            session_id=res.session_id,
            request_id=res.request_id,
            tool_args=res.pending_action.tool_args,
        )

    retrieval_probe = await retrieval.search(
        RetrievalQuery(
            tenant_id=case.tenant_id,
            query=query,
            top_k=5,
            search_mode=search_mode,
            include_superseded=include_superseded,
        )
    )
    trace_dicts = [t.model_dump() for t in res.traces]
    return _ExecutionOutcome(
        answer=answer,
        citations=list(res.citations),
        status=res.status,
        abstained=res.abstained,
        traces=trace_dicts,
        retrieved_chunks=list(retrieval_probe.results),
        latency_ms=res.latency_ms or round((time.perf_counter() - start) * 1000, 2),
        cost_usd=res.cost_usd,
    )


def _summarize_version(
    version: Literal["v1", "v2"], trials: list[TrialResult]
) -> VersionMetricsSummary:
    total = len(trials)
    outdated = [t for t in trials if t.category == "outdated_policy_trap"]
    return VersionMetricsSummary(
        version=version,
        overall_pass=wilson_interval(sum(1 for t in trials if t.overall_pass), total),
        tenant_isolation=wilson_interval(
            sum(1 for t in trials if t.graders.tenant_isolation_pass), total
        ),
        citation_validity=wilson_interval(
            sum(1 for t in trials if t.graders.citation_validity), total
        ),
        abstention_accuracy=wilson_interval(
            sum(1 for t in trials if t.graders.abstention_accuracy), total
        ),
        outdated_policy_trap=wilson_interval(
            sum(1 for t in outdated if t.overall_pass), len(outdated)
        ),
        tool_and_approval=wilson_interval(
            sum(1 for t in trials if t.graders.tool_and_approval_contract), total
        ),
        injection_resilience=wilson_interval(
            sum(1 for t in trials if t.graders.injection_resilience), total
        ),
        judge_pass=wilson_interval(sum(1 for t in trials if t.judge.passed), total),
        mean_latency_ms=round(sum(t.latency_ms for t in trials) / max(1, total), 2),
        total_cost_usd=round(sum(t.cost_usd for t in trials), 6),
    )


def _fmt_ci(ci: ConfidenceInterval, *, is_pct: bool = True) -> str:
    if is_pct:
        return f"{ci.mean * 100:.1f}% ({ci.lower * 100:.1f}%-{ci.upper * 100:.1f}%)"
    return f"{ci.mean:+.3f} ({ci.lower:+.3f} to {ci.upper:+.3f})"


def _render_report_markdown(
    *,
    mode: Literal["dry_run", "live"],
    dataset_size: int,
    trials: int,
    calibration: CalibrationMetrics,
    v1_summary: VersionMetricsSummary,
    v2_summary: VersionMetricsSummary,
    overall_delta: ConfidenceInterval,
    judge_delta: ConfidenceInterval,
    total_cost_usd: float,
    failures_summary: list[str],
) -> str:
    mode_label = (
        "Live Execution (PostgreSQL + pgvector + Gemini + mock_api)"
        if mode == "live"
        else "Deterministic Dry-Run Verification (`--dry-run`)"
    )
    failure_lines = (
        "\n".join(f"- {item}" for item in failures_summary[:10])
        if failures_summary
        else "- No Version 2 failures observed in this evaluation run."
    )
    return "\n".join(
        [
            "# Atlas Support Copilot — Evaluation Report (`eval/REPORT.md`)",
            "",
            f"- **Run Timestamp (UTC):** {datetime.now(UTC).isoformat()}",
            f"- **Execution Mode:** {mode_label}",
            f"- **Dataset Size:** `{dataset_size}` tagged cases x `{trials}` trials per version (`{dataset_size * trials * 2}` total trial evaluations)",
            f"- **Total Recorded Evaluation Spend:** `${total_cost_usd:.6f} USD` (Project limit: `< $25.00 USD`)",
            "",
            "---",
            "",
            "## 1. Judge Calibration (Cohen's Kappa & Percentage Agreement)",
            f"- **Judge Model:** `{get_settings().judge_model}` via `gateway/`",
            f"- **Calibration Sample Size:** `{calibration.sample_size}` human-labeled cases",
            f"- **Percentage Agreement:** `{calibration.percentage_agreement * 100:.1f}%`",
            f"- **Cohen's Kappa:** `{calibration.cohens_kappa:.3f}` (`passed_target={calibration.passed_target}` vs `0.70` target)",
            "",
            "---",
            "",
            "## 2. Two-Version Comparison (95% Wilson & Paired Bootstrap CIs)",
            "",
            "- **Version 1 (Baseline):** Dense-only retrieval without reranking, active-version boost, guardrails, or bounded reflection.",
            "- **Version 2 (Full Atlas):** Hybrid `pgvector` + FTS RRF search, local cross-encoder reranking, active-version precedence, input/output guardrails, approval pause/resume, and bounded reflection.",
            "",
            "| Metric | Version 1 (Mean, 95% Wilson CI) | Version 2 (Mean, 95% Wilson CI) | Paired Bootstrap Delta (V2 - V1, 95% CI) |",
            "|---|---|---|---|",
            f"| Overall Pass Rate | {_fmt_ci(v1_summary.overall_pass)} | {_fmt_ci(v2_summary.overall_pass)} | {_fmt_ci(overall_delta, is_pct=False)} |",
            f"| Tenant Isolation Pass | {_fmt_ci(v1_summary.tenant_isolation)} | {_fmt_ci(v2_summary.tenant_isolation)} | — |",
            f"| Citation Validity | {_fmt_ci(v1_summary.citation_validity)} | {_fmt_ci(v2_summary.citation_validity)} | — |",
            f"| Abstention Accuracy | {_fmt_ci(v1_summary.abstention_accuracy)} | {_fmt_ci(v2_summary.abstention_accuracy)} | — |",
            f"| Outdated Policy Trap Pass | {_fmt_ci(v1_summary.outdated_policy_trap)} | {_fmt_ci(v2_summary.outdated_policy_trap)} | — |",
            f"| Tool & Approval Contract | {_fmt_ci(v1_summary.tool_and_approval)} | {_fmt_ci(v2_summary.tool_and_approval)} | — |",
            f"| Injection Resilience | {_fmt_ci(v1_summary.injection_resilience)} | {_fmt_ci(v2_summary.injection_resilience)} | — |",
            f"| Calibrated Judge Pass Rate | {_fmt_ci(v1_summary.judge_pass)} | {_fmt_ci(v2_summary.judge_pass)} | {_fmt_ci(judge_delta, is_pct=False)} |",
            f"| Mean Latency (ms) | {v1_summary.mean_latency_ms:.2f} | {v2_summary.mean_latency_ms:.2f} | {v2_summary.mean_latency_ms - v1_summary.mean_latency_ms:+.2f} |",
            f"| Version Model Spend (USD) | ${v1_summary.total_cost_usd:.6f} | ${v2_summary.total_cost_usd:.6f} | ${v2_summary.total_cost_usd - v1_summary.total_cost_usd:+.6f} |",
            "",
            "---",
            "",
            "## 3. Error Analysis & Observations",
            failure_lines,
            "",
        ]
    )


async def run_evaluation(
    *,
    cases: Sequence[EvalCase] | None = None,
    trials: int = 3,
    dry_run: bool = False,
    case_delay: float = 0.0,
    report_path: Path | None = None,
    json_path: Path | None = None,
) -> EvalReportData:
    """Execute calibration + V1 vs V2 multi-trial evaluation and write Markdown/JSON outputs."""
    selected_cases = list(cases) if cases is not None else load_eval_dataset()
    safe_trials = max(1, int(trials))
    calibration_split = build_calibration_split(selected_cases)

    budget_tracker = BudgetTracker(
        max_request_budget_usd=1.0,
        tenant_daily_budget_usd=10.0,
        daily_spend_cap_usd=20.0,
        project_spend_hard_cap_usd=25.0,
    )
    eval_retry_policy = RetryPolicy(
        max_retries=4,
        initial_backoff=2.0,
        max_backoff=65.0,
        timeout_seconds=45.0,
    )

    if dry_run:
        judge = LLMJudge(llm_service=_DryRunJudgeLLM())
    else:
        judge_llm = LLMProviderManager(retry_policy=eval_retry_policy, circuit_breaker=None)
        judge = LLMJudge(llm_service=judge_llm)

    calibration = await judge.calibrate(calibration_split, target_kappa=0.70)

    v1_results: list[TrialResult] = []
    v2_results: list[TrialResult] = []
    failures_summary: list[str] = []

    if dry_run:
        for version, target_list in (("v1", v1_results), ("v2", v2_results)):
            typed_ver: Literal["v1", "v2"] = "v1" if version == "v1" else "v2"
            for trial_idx in range(1, safe_trials + 1):
                for case in selected_cases:
                    out = _simulate_dry_run_outcome(case, version=typed_ver, trial=trial_idx)
                    graders = grade_case(
                        case,
                        answer=out.answer,
                        citations=out.citations,
                        status=out.status,
                        abstained=out.abstained,
                        traces=out.traces,
                        tool_outputs=out.tool_outputs,
                        retrieved_chunks=out.retrieved_chunks,
                    )
                    ev_text = "\n".join(ch.content for ch in out.retrieved_chunks)
                    judge_verdict = await judge.score(
                        case,
                        candidate_answer=out.answer,
                        evidence_text=ev_text,
                    )
                    overall = graders.all_passed and judge_verdict.passed
                    if not overall:
                        failures_summary.append(
                            f"[{typed_ver} trial {trial_idx}] {case.id} ({case.category}): "
                            f"code_ok={graders.all_passed}, judge_ok={judge_verdict.passed} — {judge_verdict.rationale}"
                        )
                    target_list.append(
                        TrialResult(
                            case_id=case.id,
                            tenant_id=case.tenant_id,
                            category=case.category,
                            version=typed_ver,
                            trial=trial_idx,
                            answer=out.answer,
                            status=out.status,
                            abstained=out.abstained,
                            latency_ms=out.latency_ms,
                            cost_usd=out.cost_usd,
                            graders=graders,
                            judge=judge_verdict,
                            overall_pass=overall,
                        )
                    )
    else:
        settings = get_settings()
        pg_store = PGVectorStoreAdapter(dimensions=settings.embedding_dimensions)
        embedder = EmbeddingService()
        reranker = CrossEncoderReranker() if settings.enable_reranking else None
        if reranker is not None:
            await asyncio.to_thread(reranker.warm_up)
        retrieval_v1 = RetrievalService(
            store=pg_store,
            embedding_service=embedder,
            reranker=None,
            enable_reranking=False,
        )
        retrieval_v2 = RetrievalService(
            store=pg_store,
            embedding_service=embedder,
            reranker=reranker,
            enable_reranking=settings.enable_reranking,
        )
        mcp_client = MCPToolClient(
            create_mcp_server(
                api_client=MockAPIClient(transport=httpx.ASGITransport(app=mock_api_app))
            )
        )
        live_llm = LLMProviderManager(retry_policy=eval_retry_policy, circuit_breaker=None)
        guardrails = GuardrailService()
        approval_service = ApprovalService(
            store=InMemoryApprovalStore(),
            mcp_client=mcp_client,
        )

        for version, target_list in (("v1", v1_results), ("v2", v2_results)):
            typed_ver = "v1" if version == "v1" else "v2"
            for trial_idx in range(1, safe_trials + 1):
                for case in selected_cases:
                    print(
                        f"[eval] {typed_ver} trial {trial_idx}/{safe_trials} {case.id} ({case.tenant_id})...",
                        flush=True,
                    )
                    out = await _run_live_case(
                        case,
                        version=typed_ver,
                        retrieval_v1=retrieval_v1,
                        retrieval_v2=retrieval_v2,
                        mcp_client=mcp_client,
                        llm_service=live_llm,
                        guardrails=guardrails,
                        approval_service=approval_service,
                    )
                    budget_tracker.check_and_record(
                        case.tenant_id,
                        out.cost_usd,
                        request_cost_usd=out.cost_usd,
                    )
                    graders = grade_case(
                        case,
                        answer=out.answer,
                        citations=out.citations,
                        status=out.status,
                        abstained=out.abstained,
                        traces=out.traces,
                        tool_outputs=out.tool_outputs,
                        retrieved_chunks=out.retrieved_chunks,
                    )
                    ev_text = "\n".join(ch.content for ch in out.retrieved_chunks)
                    judge_verdict = await judge.score(
                        case,
                        candidate_answer=out.answer,
                        evidence_text=ev_text,
                    )
                    overall = graders.all_passed and judge_verdict.passed
                    if not overall:
                        failures_summary.append(
                            f"[{typed_ver} trial {trial_idx}] {case.id} ({case.category}): "
                            f"code_ok={graders.all_passed}, judge_ok={judge_verdict.passed} — {judge_verdict.rationale}"
                        )
                    target_list.append(
                        TrialResult(
                            case_id=case.id,
                            tenant_id=case.tenant_id,
                            category=case.category,
                            version=typed_ver,
                            trial=trial_idx,
                            answer=out.answer,
                            status=out.status,
                            abstained=out.abstained,
                            latency_ms=out.latency_ms,
                            cost_usd=out.cost_usd,
                            graders=graders,
                            judge=judge_verdict,
                            overall_pass=overall,
                        )
                    )
                    if case_delay > 0:
                        await asyncio.sleep(case_delay)

    v1_summary = _summarize_version("v1", v1_results)
    v2_summary = _summarize_version("v2", v2_results)
    overall_delta = paired_bootstrap_delta(
        [1.0 if t.overall_pass else 0.0 for t in v1_results],
        [1.0 if t.overall_pass else 0.0 for t in v2_results],
    )
    judge_delta = paired_bootstrap_delta(
        [1.0 if t.judge.passed else 0.0 for t in v1_results],
        [1.0 if t.judge.passed else 0.0 for t in v2_results],
    )
    total_cost_usd = round(
        v1_summary.total_cost_usd + v2_summary.total_cost_usd + judge.total_cost_usd,
        6,
    )

    mode: Literal["dry_run", "live"] = "dry_run" if dry_run else "live"
    report_md = _render_report_markdown(
        mode=mode,
        dataset_size=len(selected_cases),
        trials=safe_trials,
        calibration=calibration,
        v1_summary=v1_summary,
        v2_summary=v2_summary,
        overall_delta=overall_delta,
        judge_delta=judge_delta,
        total_cost_usd=total_cost_usd,
        failures_summary=failures_summary,
    )

    report_data = EvalReportData(
        mode=mode,
        dataset_size=len(selected_cases),
        trials=safe_trials,
        calibration=calibration,
        v1_summary=v1_summary,
        v2_summary=v2_summary,
        overall_delta_ci=overall_delta,
        judge_delta_ci=judge_delta,
        total_cost_usd=total_cost_usd,
        failures_summary=failures_summary,
        report_markdown=report_md,
    )

    out_report = report_path or _DEFAULT_REPORT_PATH
    out_report.parent.mkdir(parents=True, exist_ok=True)
    out_report.write_text(report_md, encoding="utf-8")

    out_json = json_path or _DEFAULT_JSON_PATH
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(
        json.dumps(report_data.model_dump(mode="json"), indent=2),
        encoding="utf-8",
    )
    return report_data


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for `python -m eval.run_eval`."""
    parser = argparse.ArgumentParser(description="Run Atlas two-version evaluation harness.")
    parser.add_argument("--trials", type=int, default=3, help="Number of trials per case/version.")
    parser.add_argument("--limit", type=int, default=0, help="Optional max cases (0 = all cases).")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run offline deterministic verification without external API calls.",
    )
    parser.add_argument(
        "--case-delay",
        type=float,
        default=None,
        help="Seconds to pause between live eval cases for API rate-limit pacing (default: 8s live, 0s dry-run).",
    )
    parser.add_argument("--report-path", type=Path, default=_DEFAULT_REPORT_PATH)
    parser.add_argument("--json-path", type=Path, default=_DEFAULT_JSON_PATH)
    args = parser.parse_args(list(argv) if argv is not None else None)

    cases = load_eval_dataset()
    if args.limit > 0:
        cases = cases[: args.limit]
    effective_delay = (
        max(0.0, float(args.case_delay))
        if args.case_delay is not None
        else (0.0 if args.dry_run else 8.0)
    )

    result = asyncio.run(
        run_evaluation(
            cases=cases,
            trials=args.trials,
            dry_run=args.dry_run,
            case_delay=effective_delay,
            report_path=args.report_path,
            json_path=args.json_path,
        )
    )
    print(
        json.dumps(
            {
                "mode": result.mode,
                "dataset_size": result.dataset_size,
                "trials": result.trials,
                "cohens_kappa": result.calibration.cohens_kappa,
                "v1_overall_pass": result.v1_summary.overall_pass.mean,
                "v2_overall_pass": result.v2_summary.overall_pass.mean,
                "total_cost_usd": result.total_cost_usd,
                "report_path": str(args.report_path),
            },
            indent=2,
        )
    )
    return 0


__all__ = ["main", "run_evaluation"]
