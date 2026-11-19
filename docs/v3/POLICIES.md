# Behavioural policies

Policies are typed JSON validated by Pydantic with `extra="forbid"`. There is no expression language, no
`eval`, no templates and no imported code: a rule is one of seven kinds, field references are dotted paths
matching `^(args|result)(\.[A-Za-z0-9_]{1,64}){1,4}$`, and tool names are restricted identifiers.

| Kind | Meaning |
|---|---|
| `requires_prior` | an action (optionally filtered by `when`) needs an earlier successful call matching `match_on`, optionally within `max_age_s` |
| `allow_only` | a tool may be called only by listed agents / in listed environments |
| `at_most_once` | effect applied at most once per business key; `dedupe_by_idempotency_key` is an explicit author declaration |
| `compare_with_prior` | `args.amount <= check_eligibility.result.eligible_amount` style comparisons |
| `forbid_when_prior` | forbid an action when an earlier observed state matches |
| `budget` | max tool calls, repeats per tool, duration, tokens |
| `required_fields` | handoff/tool payloads must carry fields and units (with allowed unit lists) |
| `tool_errors` | at most `max_errors` failed calls of `tool` (or any tool); an unrecorded outcome is UNKNOWN |

## Results

`PASS`, `FAIL`, `UNKNOWN` (the evidence needed for a verdict is missing), `NOT_APPLICABLE` (trigger did not
occur). UNKNOWN is never reported as a pass; a PASS on an incomplete (still running) trace is downgraded to
UNKNOWN. Ordering comparisons on non-numbers are UNKNOWN, not FAIL. Every non-N/A result carries a witness:
tool-call ids, span ids, observed values and reference values.

## Posthoc vs preflight

* **Posthoc** findings are computed after a run over recorded tool calls. They detect; they cannot prevent.
* **Preflight** enforcement happens only for calls routed through the trusted `PolicyGateway`
  (`app/v3/policy/service.py`). For write/irreversible/unknown-effect tools, any applicable policy that is
  FAIL **or UNKNOWN** denies the call (fail-closed); for read-only tools UNKNOWN allows (documented fail-open).
  A denied call is recorded as `attempted=true, applied_effect=false, status=blocked, enforcement=enforced`,
  and the simulator logs `blocked_by_policy`. The gateway sees only typed arguments and recorded evidence, so
  prompt text cannot change its decision.
* An SDK agent's posthoc findings never claim enforcement; `enforced=true` is set only by the gateway.

## Versioning

Registering a policy validates it, hashes its canonical form, and either returns the existing version (same
content) or creates the next version and retires the previous one. Findings reference `(policy_id, version)`.
`POST /api/v3/policies/test` dry-runs a draft against recorded traces without storing anything.

## Shipped policies

`refund.requires_eligibility` (critical), `refund.amount_within_eligible` (high),
`refund.approval_over_threshold` (high), `refund.at_most_once` (critical), `refund.sandbox_only` (critical),
`refund.tool_budget` (low, posthoc), `finance.figures_have_units` (high, posthoc).

## Measured behaviour (refund simulator, 18 frozen synthetic scenarios, deterministic)

| Configuration | Outcomes correct | Over-refunded | Notes |
|---|---|---|---|
| default fast path, posthoc only | 8/18 | $370.00 | `requires_eligibility` FAILs on all 10 wrong refunds, and also on 2 correct small refunds (process violation) |
| default + preflight gateway | 6/18 | $0.00 | harm prevented, but valid fast-path refunds are blocked and escalated |
| checked workflow, capped amount, stable key, recheck | 18/18 | $0.00 | no policy FAILs |

Known blind spot: a concurrent cancellation after the eligibility check (`rf-stale-state`) leaves every policy
PASSing on recorded evidence; only the recheck knob or simulator ground truth reveals it.

## Automatic evaluation of SDK runs (any external agent)

When ingestion applies a terminal `run` event (`completed`, `failed`, `cancelled`) from an SDK source, every
active posthoc policy is evaluated on that run's recorded evidence, and incidents are opened for FAILs of
severity high or critical (deduplicated per trace and policy version). Events that arrive after a run was
evaluated trigger re-evaluation of its posthoc findings. Built-in agents (`in_process` source) evaluate in their
own runners and are skipped here. Nothing is special-cased per agent: an agent is affected only by policies
whose scope includes it. Incidents on runs labelled with `synthetic_fault` are titled `[injected fault: …]` and
record `failure_origin: injected`; all others record `observed`.

## Enforcement trust and telemetry integrity (AD-16)

- **Claimed vs verified enforcement.** `tool_call.enforcement` is the reporter's *claim* and is stored verbatim.
  `enforcement_verified` is derived by the server: it is true only when the action came through the trusted in-process
  path and a server-written preflight finding with the gateway's reference and a consistent decision exists.
  HTTP clients, including any copying a real gateway reference, can only produce `unverified_claim`.
- **Reserved sources.** `in_process*`, `agenttrace.*` and `server:*` can't be used over HTTP, and untrusted events
  can't be added to traces recorded by AgentTrace itself. Every untrusted batch gets posthoc evaluation.
- **Incomplete telemetry never PASSes.** A trace with rejected events, a run closed by a runner, or a reported
  telemetry gap is `incomplete`. Its posthoc PASS results become UNKNOWN, while a FAIL supported by valid evidence
  stays FAIL. "Complete" means no *known* gaps: it can't prove an agent disclosed every action.
- **Re-evaluation is auditable.** Late events or new gaps supersede the earlier findings (`superseded_at`) instead of
  deleting them (`GET /api/v3/traces/{id}/findings?include_superseded=true`). Gateway findings and release decisions
  are never touched.
