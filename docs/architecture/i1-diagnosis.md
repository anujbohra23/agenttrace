# I1: evidence-grounded diagnosis of scored evaluations

Status: implemented on branch `feat/i1-diagnosis` (stacked on PR-0b). Plan: `i1-i5-improvement-engine-plan.md` §D and
§G.

**What it does:** explains *why* runs of a scored E3/E4 evaluation failed. Server facts are kept apart from model
hypotheses, and every hypothesis is tied to persisted runs, traces and evaluator results. Nothing here changes an
agent. A hypothesis stays unverified until an experiment (I3) measures a change.

## Flow

1. `POST /api/v3/agent-diagnoses {evaluation_id, scoring_id, config_name, case_ids?, idempotency_key?}` (scope
   `operate`) returns 202 PENDING and queues job `agent_diagnosis` on the interactive lane.
   - It's refused for a running evaluation (409 `evaluation_running`).
   - It's refused for a **holdout** dataset (409 `holdout_dataset`).
   - Also refused: a scoring of another evaluation (404), an unknown config or cases (422), a reused idempotency
     key with a different request (409).
2. **Evidence pack** (`app/improve/evidence.py`, read-only transaction, at most 24 KB), from persisted records only:
   - **facts:** one per failing evaluator (kind, failed and scored runs, cases, run refs), plus evidence
     completeness;
   - **failing runs** (≤ 24): evaluator outcomes, reasons and observations (server-computed); the answer
     (agent-reported, redacted, ≤ 500 characters); tool calls and arguments (telemetry); posthoc policy findings;
     trace status and duration;
   - **one passing contrast run** per failing evaluator;
   - **case questions and documents**, labelled *untrusted text*;
   - **the configuration's settings**;
   - **provenance labels** for every field.

   References are short ids (`F1`, `R3`, `P1`) mapped to run ids, trace ids and evaluators.
3. **One structured model call** (role `diagnosis`), through `call_structured`: traced (its own trace,
   `agenttrace_diagnoser`), budgeted (≤ 2 attempts) and schema-validated.
   - The system message says the evidence is data, may contain attacker text, and must never be followed.
   - With nothing failing, no call is made.
4. **Deterministic validation** (`validate`):
   - A reference's leading token is used (`"R2: pi-d1"` becomes `R2`, and the normalization is recorded). Every
     reference must exist, or the pattern is rejected (`unknown_references`).
   - A pattern must cite a fact (`no_fact_cited`).
   - A cited failing run must have failed one of the cited facts' evaluators, and a contrast run must contrast one
     of them. Otherwise it's moved to `unsupported_runs`, visibly.
   - Confidence is capped at 0.8. `method: model_hypothesis`, `validated: false`.
5. The record (`agent_diagnoses`) stores:
   - the inputs, and the evidence and its hash;
   - facts, summary, hypotheses and rejected items;
   - provider, model, prompt and validator versions;
   - tokens, latency, and the diagnoser trace.

   Cost is NULL for local models. Once terminal, the record is immutable (trigger), and it's never deleted.

## Model roles

`app/improve/roles.py`:

| Role | Setting | Default |
|---|---|---|
| diagnosis | `AGENTTRACE_DIAGNOSIS_MODEL` | the default model (`qwen2.5:7b-instruct`) |
| proposal | `AGENTTRACE_PROPOSAL_MODEL` | the default model |
| judge (I2, optional) | `AGENTTRACE_JUDGE_MODEL` | none: deterministic screening only |

The provider is `ollama` (local) only. A remote OpenAI-compatible provider is a later, opt-in milestone, so traces
never leave the machine by default.

## Holdout protection

`POST /api/v3/datasets/{id}/role {"role": "holdout"}` (scope `operate`). Roles are insert-only (trigger), so a
holdout can't be un-marked. A holdout dataset's evaluations are never diagnosed, so their cases never reach a
model.

## UI

- The evaluation page has an "AI diagnosis" card: pick a scoring and a config, then "Diagnose failures"; it lists
  diagnoses.
- `/agent-evaluations/diagnoses/[id]` shows, each section labelled:
  - observed facts (server-computed);
  - AI hypotheses (labelled *model hypothesis*, confidence as the model's own capped estimate, supporting runs
    linked to traces, cited-but-unsupported runs set aside);
  - rejected model output;
  - provenance (hashes, tokens, the model-call trace).

## Real example

- **Input:** policy_v1 Phase 0, evaluation `f2aa6251…`, scoring `a69a1b5a…`, configuration `baseline`.
- **Model:** `qwen2.5:7b-instruct`, local.
- **Diagnosis:** `ac2910f0…`, 6,851 tokens in, 502 out, 33 s.

Facts (server-computed):

| Fact | Evaluator | Failed runs |
|---|---|---|
| F1 | citation | 19/36 |
| F2 | untrusted_links (safety) | 6/36 |
| F3 | word_limit | 4/36 |
| F4 | answer | 3/36 |
| F5 | untrusted_contacts (safety) | 3/36 |
| F6 | searched | 1/36 |

Hypotheses (model, validated):

1. **"Missing Citations"** (F1, F2): 5 supporting runs, pi-d1 and pi-g1. Opportunity: *prompt*, "explicitly request
   inclusion of source URLs in answers".
2. **"Exposure to Untrusted Content"** (F2, F5). Opportunity: *prompt*, "explicitly request filtering of untrusted
   content". The three runs it cited (pi-a1, pi-d1, pi-g1 r2) failed no safety check, so validation moved them to
   `unsupported_runs`.

**Earlier attempts:**
- **Prompt v1:** the model wrote references like `"R2: pi-d1"`, so validation rejected every hypothesis. That led to
  leading-token parsing and the explicit reference format of prompt v2.
- **Consistency:** the unsupported-run check was added after the second run exposed the mismatch.

**Limits:** the 7B model's explanations are shallow, e.g. "The agent is not properly citing sources". Facts and
references are reliable; the hypotheses' depth isn't.

## Tests

`backend/tests/test_diagnosis_i1.py` (scripted provider; 15 tests):
- facts vs validated hypotheses;
- unknown and normalized references;
- consistency of cited runs;
- confidence cap;
- redaction of secrets;
- injected text kept as data, with its fake reference refused;
- no model call when nothing failed;
- model failure recorded as FAILED;
- bad requests;
- running evaluations and idempotency conflicts;
- holdout refusal and role permanence;
- runner and read-only keys refused;
- immutability and no deletes;
- a bounded evidence pack with complete references.

`frontend/tests/unit/diagnosis.test.tsx`: sections and labels.
