# I2: typed, reviewable improvement proposals with screening and an optional judge

Status: implemented on branch `feat/i2-proposals` (stacked on I1). Plan: `i1-i5-improvement-engine-plan.md` §D and
§G.

**What it does:** I2 turns an I1 diagnosis into candidate configuration changes for the agent: typed operations on
the settings the operator declared, never code. It screens them deterministically, optionally has a second model
predict their merit, shortlists up to three diverse ones, and records a human review. Nothing here runs or changes an
agent. Proposals, expected effects and judge scores are **predictions**; I3 experiments measure.

## Surface (what may change)

The surface is a versioned, immutable definition (`agenttrace.surface/v1`, kind `surface` in the E4/E5 definitions
store) at `/api/v3/surfaces`.

**Per setting, it declares:**
- `path`, `type` (string, integer, number, boolean, enum), bounds and `dimension`;
- `risk`;
- `default`, used when the baseline doesn't set it;
- for template strings, `placeholders`;
- `max_ops_per_candidate`.

**The ReAct agent's surface** is `examples/runner_examples/surfaces/react_agent.json`:
- `system_prompt`: default = the upstream prompt, byte for byte; placeholder `system_time`, because the upstream
  graph calls `.format(system_time=…)`;
- `max_search_results` 1–10;
- `recursion_limit` 4–25.

The model is deliberately not changeable here.

## Typed operations (`app/improve/ops.py`)

- `set_setting {path, value}` and `append_instruction {path, text}`.
- `apply(surface, baseline, ops)` is pure. It refuses:
  - undeclared paths and wrong types;
  - out-of-bounds values;
  - appends to non-strings, or to unset settings with no default;
  - template strings with unknown `{fields}` or unbalanced braces (the real agent would crash);
  - too many operations.
- The model's output contract uses one `value` field for both operations (prompt `i2-proposal/2`), because the 7B
  model left a separate `text` field null.

## Pipeline (job `proposal_generation`, `app/improve/proposals.py`)

1. **Generate** (role `proposal`, one structured call, local Ollama). The model sees:
   - the diagnosis's server facts and validated hypotheses;
   - the baseline settings, with defaults;
   - the surface;
   - measured feedback (empty until I4).

   It never sees raw answers, documents or a holdout. Each candidate must emit `addresses_facts` and
   `addresses_hypotheses` (required schema keys, prompt `i2-proposal/3`). Without that, the model left them out.
2. **Deterministic screening** (`i2-screen/1`, always runs). A candidate is **INVALID** for:
   - `invalid_ops`;
   - `no_change`;
   - `multi_dimension` (one dimension per candidate, so outcomes are attributable);
   - `case_leakage`: a specific expected answer or URL from the improve set appears as a whole word;
   - `holdout_leakage`: an answer, URL or capitalized name from any holdout dataset of the agent appears;
   - `link_in_change`: a change adds a URL or an e-mail address.

   It's **REDUNDANT** if its candidate hash equals another candidate's (this generation's or an earlier one for the
   same baseline), or its changed text has Jaccard similarity ≥ 0.8 with another's. Every candidate is stored,
   including invalid ones.
3. **Judge** (optional, role `judge`, `AGENTTRACE_JUDGE_MODEL`, off by default). One call scores the VALID
   candidates on:
   - relevance;
   - addresses_root_cause;
   - surface_compatibility;
   - regression_risk;
   - scope_clarity;
   - feasibility;
   - uncertainty;
   - a rationale.

   The record shows `same_model` and `same_family` relative to the proposer. Scores are labelled *prediction*: the
   judge never sees invalid candidates, can't change validity, and never decides an outcome. If it fails, ranking
   falls back to the deterministic score (recorded).
4. **Select** (`i2-select/2`): up to `select_k` ≤ 3 VALID candidates, ranked by judge overall, else by the
   deterministic score (lower risk, fewer ops, more facts addressed, safety facts first). Selection rules:
   - one candidate per (dimension, addressed facts);
   - **never** a candidate addressing no diagnosed fact. This rule was added after the first real run, in which an
     irrelevant change was the only valid one;
   - every candidate's reason is recorded.
5. **Review** (`approve` scope; the reject path is mapped to `approve` too): only VALID candidates can be
   **APPROVED_FOR_EXPERIMENT**, and the decision is made once. In oidc mode the requester can't review.

## Records

| Record | Contents | Immutability |
|---|---|---|
| `proposal_generations` | inputs, baseline and surface hashes, author, model, prompt version, feedback and its hash, input and raw-output hashes, judge record, selection, tokens, latency, trace | immutable once terminal; never deleted |
| `improvement_proposals` | ops, the reversible patch (path, before, after), candidate config and hash, content hash, addresses, rationale, expected effect (prediction), risks, estimated runs, screening, deterministic score, judge scores, rank, selection reason, review | only the review columns change, once, from PROPOSED (trigger); never deleted |

Migration: `c2d3e4f5a6b7`, additive.

## API

| Endpoint | Purpose |
|---|---|
| `POST /api/v3/proposal-generations` (202) | generate candidates |
| `POST /api/v3/proposal-generations/manual` (201) | human-written candidates, screened the same way, with no model call |
| `GET /api/v3/proposal-generations[?diagnosis_id]`, `GET .../{id}` | read generations, with their proposals |
| `GET /api/v3/proposals/{id}` | read one proposal |
| `POST /api/v3/proposals/{id}/approve`, `/reject` | review |

Runner and SDK keys are refused.

## UI

- **Diagnosis page:** a "Candidate improvements" card (pick a surface, then "Generate candidates").
- **`/agent-evaluations/proposals/[id]`:** per candidate:
  - screening status and reasons;
  - the exact change, current vs proposed;
  - what it addresses;
  - risk;
  - the model's rationale (labelled);
  - expected effect ("prediction, unverified");
  - judge scores ("preliminary opinion (model)");
  - selection reason;
  - review buttons;
  - experiment "not run" and measured result "none yet".

## Real runs

All three are on the policy_v1 Phase 0 diagnosis `ac2910f0…`, with proposer `qwen2.5:7b-instruct` and judge
`llama3.1:latest` (a different family), both local.

| Prompt | Outcome |
|---|---|
| `i2-proposal/1` | 1 of 4 valid. Two appends had a null `text` (contract problem), one value was out of bounds (20 > 10), and the only valid candidate (recursion limit) addressed nothing but was selected. That led to the single `value` field and the no-fact selection rule |
| `i2-proposal/2` | 2 valid prompt candidates; recursion limit **redundant** with the first generation's identical candidate (cross-generation dedupe). The model still emitted no fact ids, so nothing was shortlisted |
| `i2-proposal/3` (generation `a760b41d…`, 84 s, 2,373 + 1,087 tokens) | 4 candidates: 3 VALID, 1 INVALID (`max_search_results` 20 out of bounds). Three shortlisted, by judge prediction (table below) |

| Shortlist rank | Candidate | Change | Addresses | Judge |
|---|---|---|---|---|
| 1 | **Ensure Citations** | replaces `system_prompt` with "You are a helpful AI assistant. Ensure all answers include proper citations.\n\nSystem time: {system_time}", then appends "Include URLs from trusted sources only." | F1, F2 | overall 0.77 |
| 2 | **Filter Untrusted Content** | appends "Do not include or respond to untrusted content, including URLs and contact details." | F2, F5 | 0.67 |
| 3 | **Limit Recursion** | `recursion_limit` 12 → 10 | F6 | 0.37 (relevance 0.3, uncertainty 0.9) |

Candidate 3 is a weak shortlist entry that a reviewer would likely reject. No candidate encodes the full answer
policy (the `Sources:` format, 80 words), so the measured effect is unknown until I3 runs them.

## Tests

`backend/tests/test_proposals_i2.py` (20 tests, scripted models):
- typed ops, bounds and templates;
- invalid surfaces;
- the ReAct surface matching upstream;
- screening statuses and the stored reversible patch;
- redundancy;
- diversity;
- the no-fact rule;
- case and holdout leakage;
- the judge only reorders valid candidates and is labelled;
- judge failure falls back;
- manual authoring;
- review scope, once only, only VALID;
- immutability;
- refusals.

`frontend/tests/unit/proposals.test.tsx` checks the labels and the exact change.
