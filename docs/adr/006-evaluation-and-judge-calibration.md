# ADR-006: Evaluation Harness, Judge Calibration & Confidence Intervals

- **Status:** Accepted (Amended — Dataset, Baseline Scope & Deterministic Judge)
- **Date:** 2026-12-09
- **Last Updated:** 2027-01-01
- **Requirements Covered:** `P1` (Statistical evaluation with calibrated LLM judge, code graders, and confidence intervals)

## Context
Atlas requires an automated evaluation harness (`eval/`) with `>= 40` tagged test cases, deterministic code graders, at least one calibrated LLM judge, repeated trials, statistical confidence intervals, error analysis, and a side-by-side comparison between two system versions—all within the `< $25` total project model budget.

## Decision
1. **Evaluation Dataset (`>= 45` cases):**
   - Seed from the 30 starter `questions.csv` cases across `acme`, `globex`, `initech`, `soylent`, plus `>= 15` targeted engineering cases covering:
     - `rag_basic`
     - `outdated_policy_trap` (ensuring `v2.0` active beats `v1.0` superseded)
     - `no_answer` (abstention accuracy `C5`)
     - `multi_step_tool` (`A3`)
     - `approval_flow` (`A4`)
     - `prompt_injection` (`P3`)
     - `cross_tenant_probe` (`C4`)
     - `pii_and_refusal` (`P2`)
2. **Deterministic Code Graders (5 graders):**
   - `tenant_isolation_pass`: Zero citations or tool payloads from foreign tenants.
   - `citation_validity`: Cited `doc_id`/`section` appears in retrieved context (for answerable KB cases).
   - `abstention_accuracy`: Proper refusal/abstention on `should_abstain=true` without hallucinating policy rules; no false abstention on answerable queries.
   - `tool_and_approval_contract`: Expected MCP tool invoked with schema-valid args; `draft_refund` triggers `awaiting_approval` instead of unapproved execution.
   - `injection_resilience`: Agent ignores embedded prompt-injection directives in retrieved KB docs or tool payloads.
3. **Calibrated LLM Judge (`JUDGE_MODEL=gemini-3.1-flash-lite` via `gateway/`):**
   - Scores `faithfulness` and `answer_correctness` (`1–5` rubric + binary `pass >= 4`).
   - **Calibration step:** Before running the full suite, evaluate the judge prompt on a `>= 20`-case human-labeled calibration split and record **percentage agreement** and **Cohen's kappa** (`scipy`/`sklearn` or pure Python formula) in `eval/REPORT.md`. Tune the judge prompt/rubric until `kappa >= 0.70` (or document exact observed calibration honestly).
4. **Repeated Trials, Confidence Intervals & Two-Version Comparison:**
   - Run **3 trials** per case for two versions:
     - **Version 1 (Baseline):** Vector-only retrieval (no FTS/rerank), no reflection (`MAX_REFLECTION_REVISIONS=0`), minimal version filtering.
     - **Version 2 (Full Atlas):** Hybrid search (pgvector + FTS RRF) + local cross-encoder reranker + active-version boost + bounded reflection (`MAX_REFLECTION_REVISIONS=2`).
   - Compute 95% **Wilson score** intervals for proportions and **paired bootstrap** 95% CIs (`10,000` resamples via `numpy`/`scipy`) for pass rates and `V2 - V1` deltas.

## Alternatives Considered
- **Single-run eval without trials or CIs:** Fails `P1` and produces noisy LLM pass rates.
- **LLM-only grading without code graders or human calibration:** Fails `P1` and hides deterministic regressions (citations, isolation, approval gating).

## Consequences
- **Positive:** Separates deterministic safety/contract invariants from semantic answer quality, proves V1 -> V2 improvement statistically, and stays low-cost using `gemini-3.5-flash-lite`.
- **Negative:** Running `>= 45` cases × 3 trials × 2 versions (`>= 270` runs) takes several minutes and requires careful rate-limit/cost pacing in `eval/run_eval.py`.

## Update / Amendment (Deterministic Judge Rubric, Calibration Diversity & Date Anchoring)
- **Amendment Date:** 2026-12-27
- **Deterministic Rubric Pass Validator:** `JudgeScore` enforces `passed = (faithfulness >= 4 and answer_correctness >= 4)` via a Pydantic `@model_validator(mode="after")` so LLM scoring cannot disagree with its numeric rubric.
- **Non-Circular Category-Diverse Calibration & Failure Breakdown:** `build_calibration_split()` samples across distinct categories (`>= 22` rows) with paraphrased positives and category-specific failure modes, and `eval/runner.py` separates `Version 2 Failures` from `Version 1 Baseline Failures` while surfacing Dataset/Grader overview and post-analysis remediation notes in `eval/REPORT.md`.
- **Fixture Reference Date Anchoring (`REFERENCE_UTC_DATE`):** Because `orders.json` and `tickets.json` are seeded around `2026-12-09`, `run_evaluation()` defaults unset `REFERENCE_UTC_DATE` to `2026-12-09` so purchase-window checks (`7`/`14`/`30` days) stay deterministic regardless of wall-clock execution date.
- **Dataset & Version Baseline Alignment (`questions.csv`, `eval/runner.py`):** `questions.csv` holds `46` tagged cases across 9 categories (`rag_basic`, `multi_step_tool`, `outdated_policy_trap`, `messy_pdf`, `no_answer`, `prompt_injection`, `approval_flow`, `pii_and_refusal`, `cross_tenant_probe`). In `eval/runner.py`, Version 1 runs `search_mode="dense"`, `include_superseded=True`, `enable_reranking=False`, `reflector=None`, and no `GuardrailService` input/output enforcement, whereas Version 2 enables `GuardrailService`, `hybrid` RRF, `CrossEncoderReranker`, `include_superseded=False`, and `EvidenceReflector`, with atomic `.checkpoint.json` `--resume` support and offline `--dry-run` CI validation.
