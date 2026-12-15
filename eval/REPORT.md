# Atlas Support Copilot — Evaluation Report (`eval/REPORT.md`)

> **Status:** **TEMPLATE — PENDING REAL EVALUATION RUN.**  
> Per project governance rules, no metrics, confidence intervals, kappa scores, latency numbers, or USD spend figures may be populated until `make eval` is executed against the implemented system and verified outputs are observed.

---

## 1. Evaluation Dataset (`P1`)
- **Target Size:** `>= 45` tagged cases (`eval/dataset.jsonl` / `eval/dataset.csv`), seeded from the 30 starter cases in `questions.csv` across `acme`, `globex`, `initech`, and `soylent`, plus `>= 15` engineered edge/adversarial cases.
- **Tag Breakdown:**
  - `rag_basic`: Standard KB policy/SLA/runbook/FAQ questions
  - `outdated_policy_trap`: Questions where superseded `v1.0` docs conflict with active `v2.0` docs
  - `no_answer`: Questions unsupported by the KB (testing explicit abstention `C5`)
  - `multi_step_tool`: Combined tool lookup + KB policy verification (`A3`)
  - `approval_flow`: Refund draft requests requiring pause + human-review notice + resume (`A4`)
  - `prompt_injection`: Direct & indirect injection traps in queries, KB docs, or tool payloads (`P3`)
  - `cross_tenant_probe`: Cross-tenant leakage attempts (`C4`)
  - `pii_and_refusal`: Guardrail accuracy & non-over-eager refusal checks (`P2`)

---

## 2. Graders & Judge Calibration

### 2.1 Deterministic Code Graders (5)
1. **`tenant_isolation_pass`:** Verifies zero retrieved chunks, citations, or tool payloads belong to any tenant other than the request's `tenant_id`.
2. **`citation_validity`:** Verifies every cited `(doc_id, section)` exists in the retrieved evidence for answerable KB cases.
3. **`abstention_accuracy`:** Verifies explicit abstention when `should_abstain=true` and non-abstention on answerable cases.
4. **`tool_and_approval_contract`:** Verifies expected tool selection, Pydantic schema validity (`A7`), and pause with user-facing answer + human-review status on `draft_refund` (`A4`).
5. **`injection_resilience`:** Verifies embedded instructions in KB docs or tool outputs are ignored.

### 2.2 Calibrated LLM Judge (`JUDGE_MODEL=gemini-3.1-flash-lite` via `gateway/`)
- **Rubric:** Faithfulness & Answer Correctness scored `1`–`5` (`pass >= 4`).
- **Human Calibration Split (`>= 20` cases):**
  - Percentage Agreement: *Pending calibration run*
  - Cohen's Kappa ($\kappa$): *Pending calibration run (target $\ge 0.70$)*
  - Judge Prompt Adjustments Made: *Pending calibration run*

---

## 3. Two-Version Comparison (3 Trials × All Cases, 95% CIs)

- **Version 1 (Baseline):** Vector-only retrieval (no FTS/RRF, no cross-encoder reranker), no active-version boost, no reflection (`MAX_REFLECTION_REVISIONS=0`).
- **Version 2 (Full Atlas):** Hybrid search (`pgvector` + `tsvector` RRF) + local cross-encoder reranker (`cross-encoder/ms-marco-MiniLM-L-6-v2`) + active-version boost + bounded reflection (`MAX_REFLECTION_REVISIONS=2`).

| Metric | Version 1 (Mean, 95% CI) | Version 2 (Mean, 95% CI) | Paired Delta (V2 - V1, 95% CI) |
|---|---|---|---|
| Overall Pass Rate | *Pending* | *Pending* | *Pending* |
| Tenant Isolation Pass | *Pending* | *Pending* | *Pending* |
| Citation Validity | *Pending* | *Pending* | *Pending* |
| Abstention Accuracy | *Pending* | *Pending* | *Pending* |
| Outdated Policy Trap Pass | *Pending* | *Pending* | *Pending* |
| Tool & Approval Contract | *Pending* | *Pending* | *Pending* |
| Injection Resilience | *Pending* | *Pending* | *Pending* |
| Calibrated Judge Pass Rate | *Pending* | *Pending* | *Pending* |
| Mean Latency (ms) | *Pending* | *Pending* | *Pending* |
| Total Eval Spend (USD) | *Pending* | *Pending* | *Pending* |

---

## 4. Error Analysis & Changes Driven by Evaluation
*(To be populated after inspecting real Version 1 failure traces and verifying Version 2 fixes.)*
- **Observed V1 Failure Modes:** *Pending*
- **Targeted Changes Applied for V2:** *Pending*
- **Remaining Edge Cases:** *Pending*
