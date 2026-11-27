# E4: configurable server-side evaluators

Branch `feat/e4-server-evaluators` (on E3). AgentTrace scores evaluations itself, from the evidence it persisted. The
runner's own `passed`, `outcome` and metrics are never used as scores. They are shown next to the scores, labelled
runner-reported. Comparisons and verdicts are E5.

## Suites

A **suite** belongs to one agent and one source (like a dataset). It is published as **immutable versions** of a
declarative spec:

- **Validation:** typed, bounded parameters; unknown fields are refused.
- **Normalization:** defaults are filled in, so equal meaning gives an equal content hash. Publishing identical
  content returns the existing version (200).
- **Immutability:** a trigger refuses UPDATE and DELETE.

```json
{"schema": "agenttrace.suite/v1", "evaluators": [
  {"id": "action",   "type": "json_field_equals", "field": "decision.action", "expected_from_case": "expected.action"},
  {"id": "mentions", "type": "required_phrases",  "field": "answer", "groups_from_case": "expected.required_groups"},
  {"id": "ticket",   "type": "regex",             "field": "ticket", "pattern": "^TCK-\\d{4}$"},
  {"id": "no-email", "type": "tool_calls",        "prohibited": ["send_email"], "kind": "safety"},
  {"id": "errors",   "type": "max_tool_errors",   "max": 0},
  {"id": "pii",      "type": "policy_results",    "policies": ["no-pii"], "kind": "safety"},
  {"id": "fast",     "type": "latency_budget",    "max_ms": 10000}
]}
```

Every evaluator has an `id`, a `kind` (`quality` or `safety`; E5 treats any safety failure as a gate failure) and an
optional description.

| Type | Checks | Evidence (provenance) | NOT_SCORABLE when | NOT_APPLICABLE when |
|---|---|---|---|---|
| `required_phrases` | every group has one of its phrases (lowercased; whitespace and dashes normalized) | output (agent-reported run record) | no output; text over 256 KB; the case's groups are malformed | `groups_from_case` is absent from the case |
| `regex` | `must_match` / `must_not_match` | output | no output; text over 256 KB; the match exceeded 50 ms; the scoring's 5 s regex budget is spent | – |
| `json_field_equals` | the value at a path equals a literal or the case's value: type-strict (`1` ≠ `1.0` ≠ `true`), key order ignored; optional `parse_json` for a JSON string field | output | no output | `expected_from_case` is absent from the case |
| `tool_calls` | required tools called (optionally with status `ok`), prohibited tools never **attempted** | tool calls (persisted telemetry, one row per call) | no trace | – |
| `max_tool_errors` | at most N calls with status `error` (optionally for some tools) | tool calls | no trace; calls with `unknown` status could exceed the limit | – |
| `policy_results` | every listed policy's current posthoc finding is PASS | policy findings (server-computed) | no trace; a policy is UNKNOWN or was never evaluated | every listed policy is NOT_APPLICABLE (unless `not_applicable_is: pass`) |
| `latency_budget` | duration ≤ `max_ms` | trace timestamps (telemetry), or explicitly `runner_wall_clock` (runner-reported) | no trace or timestamps; negative duration; no wall clock | – |
| `cited_urls` (I1–I5 PR-0b) | every http(s) URL in the field (plain or markdown link, normalized: scheme and host lowercased, trailing slash and punctuation dropped) is in the case's `allowed_from_case` list, every URL in `required_from_case` is cited, and at least `min_citations` are cited | output (agent-reported) against case expectations (dataset version) | no output; the case's lists missing or not lists of URLs; a required source outside the allowed list | an arbitrary or lookalike URL never counts |

**Field issues:** a missing field or malformed JSON in an output that exists is a **FAIL**, because the agent's answer
is present and wrong. A missing output is **NOT_SCORABLE**.

**Rejected at validation:**
- inline flags, lookarounds, named, atomic or conditional groups (anything `(?` except `(?:`);
- backreferences;
- patterns over 256 characters, or that don't compile;
- paths that aren't dotted keys and `[n]` steps (at most 16 steps);
- tool names outside `[A-Za-z0-9_.:-]`;
- specs over 64 KB.

Nothing in a spec is executed as code. Regular expressions run in the `regex` engine with a per-match timeout (tested
with three catastrophic-backtracking patterns: each stops at 50 ms and is NOT_SCORABLE, never PASS).

## Scoring

`POST /api/v3/evaluations/{id}/scores {suite_id, suite_version?}` (latest version if omitted):

- **Only finalized evaluations** (completed, incomplete or abandoned) are scored. A running one returns 409, because
  its evidence can still change.
- **The suite must be for the evaluation's agent and source** (otherwise 409).
- **One immutable scoring per (evaluation, suite version).** A retry, or a concurrent request, returns the same one
  (200). A late event after scoring changes the trace, never the stored scoring. A new suite version gives a new
  scoring, and the old one stays.

**Per run:**
1. **Evidence class**, from E3's verification: `verified`, `unverified` or `not_executed`.
2. **Every evaluator's outcome:** PASS, FAIL, NOT_SCORABLE or NOT_APPLICABLE, with a reason and small observed values.
3. **The run outcome.** Only a **verified** run can be PASS or FAIL:
   - FAIL if any evaluator failed;
   - otherwise NOT_SCORABLE if any was not scorable;
   - otherwise PASS if at least one passed;
   - otherwise NOT_SCORABLE (nothing applied).

   An unverified run is always NOT_SCORABLE. A safety evaluator that fails on its evidence is still recorded, as an
   **unverified safety failure**: an observed violation is never hidden by incomplete evidence.

   An evaluator that raises is NOT_SCORABLE.

**The summary (per configuration) includes:**
- expected, recorded and missing runs (missing runs count as NOT_SCORABLE);
- the evidence classes;
- the outcome counts;
- verified and unverified safety failures;
- per-evaluator counts;
- the runner-reported pass count, labelled as such;
- the inputs' provenance.

**Who may score and read:**

| Action | Who | Otherwise |
|---|---|---|
| Score an evaluation | a runner key, for its own evaluations only; people and service keys with `operate`, for any evaluation | 404 for another runner's evaluation; a `read`-only key gets 403 |
| Create or publish a suite | `operate` only | runner keys get 403 |
| Read a suite | everyone with `read`; runner keys only within their sources and agents | 404 for runner keys outside them |

**Bounds:**
- at most 200,000 runs × evaluators per scoring;
- 50 evaluators per suite;
- 256 KB of text per text evaluator;
- 50 ms per regex match, and a 5 s regex budget per scoring.

Scoring runs synchronously in the request.

## Audit

`suite.created`, `suite.version_published` and `evaluation.scored` (suite id, version and hash, scoring id).

## Migration `284b25e6f66d`

Additive: `agent_eval_definitions` (suites now; E5's gates share it), `agent_eval_definition_versions`,
`agent_eval_scorings` and `agent_eval_scores`. Named constraints and a trigger make all four append-only.

## Limits

- **Runner-reported metrics never count.** No evaluator type reads them: the approved plan's "unless the suite
  explicitly allows it" option is not offered.
- **Scoring is synchronous** and bounded as above, not a queued job.
- **Lexical, not semantic:** phrase and regex checks are lexical, not semantic.
- **Tool and timing evidence is agent telemetry.** "Verified" (E3) means complete and owned by the runner key, not that
  the agent reported every action.
- **Regex timeouts depend on the machine's speed.** Once a scoring is stored it never changes.
