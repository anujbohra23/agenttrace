# Architecture decision register

Date: 2026-11-17 · Companion to `agenttrace-v2-rfc.md`, `phased-implementation-plan.md`, `runner-poc.md` and
`m1-implementation-plan.md`.

**Status meanings:**
- **Approved**: the project owner explicitly accepted it as engineering direction. That does not mean customers want
  it; see the market assumptions below.
- **Proposed**: recommended here, not yet accepted.
- **Open**: needs information we don't have, usually customer evidence.

**Implementation state (2026-11-18):** M1 PR-1 (CI, AD-14) is merged to `main` (`54ae3d5`). The runner POC (`64d4453`, branch `feat/runner-poc`) and M2 PR 1 (branch `feat/m2-runner-foundation`) are committed locally, pending review.
Nothing else here is implemented.

> **Engineering direction vs market evidence.** The approvals on 2026-11-17 settle *how we build*. They don't settle
> whether customers will adopt or pay for it. Assumptions about customer demand are tracked separately as hypotheses
> H1–H6 (§0) and stay **unvalidated** until there is customer evidence.

| Id | Decision | Status |
|---|---|---|
| AD-01 | Modular monolith control plane (api, worker, web from one codebase), not microservices | **Approved** (2026-11-17) |
| AD-02 | Agent execution happens in a separately deployed, customer-hosted runner, never inside the control plane | **Approved** (2026-11-17) |
| AD-03 | Framework-agnostic contracts (manifest, run request/result, V3 event model) with thin per-framework adapters | **Approved** (2026-11-17) |
| AD-04 | Initial deployment: SaaS control plane + customer-side runner; same images self-hostable for design partners | **Approved** (2026-11-17) as the initial target. Customer acceptance of sending trace data to SaaS is hypothesis H3 |
| AD-05 | Second execution adapter: generic Python entrypoint first; the next framework adapter is chosen from design-partner stacks | **Approved** (2026-11-17) |
| AD-06 | First marketable workflow: an "agent regression gate" in CI (Agent CI), subject to the validation criteria below | **Approved as the MVP workflow** (2026-11-17). Demand **unvalidated** (H1, H2, H6) |
| AD-07 | Customer-supplied evaluator code runs only on the customer side; the control plane runs declarative evaluators and operator-installed plugins | **Approved** (2026-11-17) |
| AD-08 | Improvement-model providers: Ollama (exists) + one OpenAI-compatible provider; native providers only on demand | **Approved** (2026-11-17) |
| AD-09 | The first runner form is a **CLI run inside the customer's CI job**; a long-lived pull runner comes later for optimization loops | **Approved** (2026-11-17). Customer acceptance is H4 |
| AD-10 | Build the runner proof of concept (`runner-poc.md`) now, before Phase 3 infrastructure | **Approved** (2026-11-17); implemented 2026-11-18 on branch `feat/runner-poc`, pending review (`runner-poc-results.md`) |
| AD-11 | Reorder the roadmap so an end-to-end external-agent evaluation demo comes second (after M1) | **Approved** (2026-11-17) |
| AD-12 | M1 = CI, containers, worker split and two data-honesty fixes, with no schema migrations | **PR-1 authorized and implemented** (branch `ci/m1-pr1`, pull request not merged). PR-2, PR-3 and PR-4 not authorized |
| AD-13 | Development-only trusted-network setting so the containerized stack works in `local` auth mode until real auth lands | Proposed, with mandatory constraints added 2026-11-17 (§5): it must not create a production authentication bypass |
| AD-14 | Pin the backend dependency set used in CI (constraints file from the verified environment) | **Approved and implemented** in M1 PR-1 (branch `ci/m1-pr1`, not merged) |
| AD-15 | M2 PR 1 runner foundation: installable `agenttrace-runner` package, one subprocess per case with enforced deadline and process-group cleanup, SDK `tool_action`, repeats with advisory comparison, isolation labels (`dev_guard`, never verified) | **Approved** (2026-11-18); implemented on branch `feat/m2-runner-foundation`, pending review (`m2-runner-foundation.md`) |
| AD-16 | **Blocker for customer pilots:** ingest must stop trusting client-supplied `enforcement="enforced"` and internal source names, and track telemetry integrity | **Approved** (2026-11-19); implemented on branch `feat/ad16-enforcement-trust`, pending review (`ad16-enforcement-trust.md`). Remaining before pilots: per-key source binding (cross-client SDK trace ownership; §5 of that doc) |

---

## 0. Market assumptions (unvalidated)

These hypotheses carry the commercial case. None has customer evidence yet. Each needs evidence before the work that
depends on it grows beyond its current milestone.

| Id | Hypothesis | Depends on it | How to validate | Status |
|---|---|---|---|---|
| H1 | Teams running tool-using agents want a pass/fail regression gate on every change | AD-06, M4 (Agent CI) | 5–10 interviews: how changes are tested today and what broke last; design-partner pilot commitments (≥ 3) | **Unvalidated** |
| H2 | Side effects of write/irreversible tools are a real blocker to testing agents today, and tool virtualization is a differentiator | AD-06 positioning, runner tool modes | interviews: ≥ 2 of the pilot agents have write/irreversible tools; partners use `deny`/`sandbox` modes in the pilot | **Unvalidated** |
| H3 | Target customers accept a SaaS control plane receiving traces, at least in reference-only payload mode | AD-04 | ask in interviews; record which partners need self-hosting | **Unvalidated** |
| H4 | Customers will run our runner CLI inside their CI with their secrets | AD-09 | ≥ 1 partner runs it in CI during the pilot | **Unvalidated** |
| H5 | The generic Python adapter's glue code is acceptable to customers | AD-05 | time-to-first-run measured with partners (target < 1 hour) | **Unvalidated** |
| H6 | Customers will pay for gated agent evaluation, as opposed to free or bundled alternatives | business model | pricing conversations with pilot partners; current competitor capabilities checked first | **Unvalidated** |

If H1 or H2 fails, revisit positioning before building beyond M2. M1 (CI, containers) and the runner POC are useful
regardless.

---

## 1. The five open questions (RFC §12)

### Q1. First customer segment: SaaS or self-hosted? (AD-04)

**Recommendation:** a SaaS control plane, with the runner on the customer side. The same container images can be
self-hosted (Docker Compose) for design partners who can't send trace content out. Don't build Helm or Kubernetes
packaging until a customer requires it.

| Option | For | Against |
|---|---|---|
| **SaaS control plane + customer runner** (recommended) | Fastest onboarding (API key + runner token). One version to operate. Agent code and secrets stay with the customer | Trace content (prompts, outputs, tool payloads) leaves the customer unless reference-only mode is used. We take on multi-tenant operations: RLS, quotas, backups, incident response |
| Self-hosted only | Data never leaves; matches security-sensitive buyers | Each install is a support burden. Upgrades are slow. Feedback loops are slow for an early product |
| Hybrid from day one (both fully supported) | Widest market | Double the testing and support surface before product fit |

**Tradeoff accepted:** self-hosting is an escape hatch for early partners, not a supported product line, until
demand is shown. Reference-only payload mode (hashes + metrics, no raw content) is what makes SaaS acceptable to
cautious buyers, so it belongs in the first runner contract, not later.

### Q2. Which framework adapter comes after LangGraph? (AD-05)

**Recommendation:** a **generic Python adapter**. The customer supplies `def run(input, config, tools) -> output`,
and tools are passed in so the runner can virtualize them. That wraps any framework (CrewAI, OpenAI Agents SDK, plain
function-calling loops) with a few lines of customer glue, so we don't need to bet on one framework early. Then add a
native adapter for whichever framework appears most among design partners.

| Option | For | Against |
|---|---|---|
| **Generic Python entrypoint** (recommended) | Covers every Python agent; cheapest; no framework version churn | Customer writes glue; tool virtualization depends on them routing tools through our wrapper |
| CrewAI / OpenAI Agents SDK / other native adapter now | Zero-glue experience for that framework | A guess about demand. Each adapter must track framework releases |
| OTel-only (no execution adapters) | Zero integration code | Observation only, so it can't run evaluations |

Observation for other frameworks comes through OpenTelemetry instrumentations (Phase 2) regardless of this choice.

### Q3. Agent CI as the first commercial milestone? (AD-06)

**Recommendation:** yes, conditionally. See §3 for the analysis and the validation criteria.

### Q4. Where may customer-supplied evaluator code run? (AD-07)

**Recommendation:** **only on the customer side** (their runner or CI job). The control plane runs:
- **declarative evaluators**: JSON configuration for exact match, regex, required phrases, JSON-schema validity,
  numeric tolerance, tool-call expectations, and policy-as-metric;
- **operator-installed plugins** (ours).

| Option | For | Against |
|---|---|---|
| **Customer side only + declarative server-side** (recommended) | No untrusted code in the multi-tenant control plane; declarative rules cover common checks | Custom evaluators can't run on server-side re-evaluation; results are reported, not recomputed |
| Sandboxed server-side customer code | Re-evaluation of history possible | Same isolation problem as hosted sandboxes (RFC §1 #5), for less benefit |
| LLM-judge only | No code at all | Unreliable as a gate; the existing deterministic-first principle rejects it |

Consequence: results from customer-side evaluators are recorded as **reported** (with evaluator name and version),
distinct from **server-computed** metrics. Gates can be configured to use either kind.

### Q5. Which model providers beyond Ollama? (AD-08)

**Recommendation:** add one **OpenAI-compatible** provider class. Many self-hosted servers and hosted services expose
that API shape, so one implementation covers a wide range. Add native provider SDKs only when a customer needs a
feature the compatible API lacks.

Scope note: this concerns only the **improvement agent and investigator** (models the control plane calls). The
customer's own agent uses whatever models it uses, inside the runner, with the customer's keys.

| Option | For | Against |
|---|---|---|
| **OpenAI-compatible provider** (recommended) | One class, wide coverage, keeps the `LLMProvider` Protocol | Provider-specific features (some structured-output modes, caching) are unavailable or differ |
| Several native SDKs | Full feature access | Dependency weight; more code paths to test |
| Ollama only | Simplest | Unacceptable for SaaS: customers won't accept a single local 7B model as the only option |

---

## 2. Deployment model: SaaS control plane + customer-side runner (AD-04, AD-09)

### Security boundaries

```mermaid
flowchart LR
  subgraph C["Customer boundary"]
    CODE["Agent code + repo"]
    SECR["Model keys · tool credentials"]
    RUN["Runner<br/>(CI job or long-lived process)"]
    TOOLS["Virtualized tools<br/>fixture · record/replay · deny"]
    PRODA["Production agents<br/>+ SDK / OTel"]
  end
  subgraph S["AgentTrace SaaS boundary"]
    API["API (TLS)<br/>auth · RBAC · workspace scoping"]
    DATA[("Postgres (RLS)<br/>object storage")]
    WK["Workers<br/>gates · stats · evaluators (declarative/ours)"]
  end
  RUN -->|"outbound HTTPS:<br/>leases, results, events"| API
  PRODA -->|"outbound: events / OTLP"| API
  RUN --- CODE
  RUN --- SECR
  RUN --- TOOLS
  API --- DATA
  WK --- DATA
```

**What crosses the boundary**
- Outbound, from the customer: events, run results and metrics. Raw inputs and outputs only if
  `payload_mode=full`.
- Inbound, to the runner: run requests (dataset case, resolved config, tool modes), always inside a response to the
  runner's own outbound request.
- Never crosses: agent source code, customer secrets, inbound connections into customer infrastructure.

### Onboarding (target: first evaluated run in under an hour)

1. Sign up and create a workspace. Create an **ingest key** (observation) and a **runner token**.
2. Observation (optional, zero-execution): add the SDK or an OTel exporter pointing at the workspace. Traces,
   policies and incidents appear.
3. Add `agenttrace.yaml` (manifest) to the repo: entrypoint, config knobs, tools with `effect` and `eval_mode`.
4. Create a dataset: upload JSONL, or select production traces to turn into cases.
5. Run `agenttrace-runner run --dataset <id> --config <file>` locally or in CI. Results, per-case traces and gate
   verdicts appear in the workspace.
6. Agent CI: add the GitHub Action (runner CLI) to the repo. The PR gets a check comparing head and base.

### Operational requirements we take on with SaaS

- **Tenancy:** RLS on every tenant table, cross-tenant tests in CI, per-workspace quotas and rate limits.
- **Availability:** ingest must accept-and-buffer when downstream processing lags. The SDK already never fails the
  agent; the runner must retry results idempotently.
- **Data:** retention per workspace, deletion on request, encrypted storage, backups with tested restore.
- **Keys:** hashed storage (exists), rotation, revocation, last-used tracking; runner tokens scoped to workspace and agents.
- **Compatibility:** versioned runner protocol; the server supports N and N-1 runner versions; a clear upgrade message
  when a runner is too old.
- **Operations:** on-call, incident response, status page, platform self-observability. Security reviews (and later
  compliance programs) are what enterprise buyers ask for. This is a real cost of the SaaS choice.
- **Cost control:** the control plane's own model calls (investigator, improvement agent) are budgeted per workspace.
  Customer agent model spend happens in their runner, on their keys.

### Why a CI-job runner first (AD-09)

The first runner doesn't need to be a long-lived daemon. In CI, the runner **is the CI job**:
- It checks out the code, runs the cases, uploads results and exits.
- The customer's CI already provides isolation, secrets and compute.
- We avoid runner fleet management, leases across long-lived processes and inbound-free connectivity design until the
  optimization loop needs repeated, server-driven runs (Phase 5).

The lease protocol (RFC §5) is still the target. The CI form is a degenerate case (lease all of a run's cases at once).

---

## 3. Is Agent CI the right first marketable workflow? (AD-06)

| | Observability + manual evaluation first | Agent CI first |
|---|---|---|
| Customer value | See traces, policies, incidents; run ad-hoc evaluations | A pass/fail gate on every change, with per-case evidence |
| Differentiation | Low: tracing and eval dashboards are a crowded category | Moderate: CI evaluation exists for prompts and LLM apps (e.g. promptfoo, LangSmith, Braintrust; **current features to verify**). Our angle is multi-step agents with virtualized tools, deterministic policy/safety gates and paired statistics |
| Integration effort for the customer | Low (SDK/OTel) | Medium: manifest, dataset, tool modes |
| Technical feasibility for us | High (mostly exists) | High: reuses event model, policies, paired stats and release gates; new are the runner CLI, the manifest and a GitHub check |
| Path to the improvement loop | Indirect | Direct: the same runner, datasets and gates are the loop's inner step |
| Willingness to pay | Unclear | Unclear: **no customer evidence exists in this repository** |

**Recommendation:** lead with **Agent CI**, delivered with observability included (it needs the same traces anyway).
Treat it as a hypothesis, not a fact.

**Smallest product that delivers tangible value: "agent regression gate"**
- runner CLI + Python and LangGraph adapters + tool modes (`fixture`, `record_replay`, `deny`);
- datasets (JSONL upload) + declarative evaluators + policy-as-metric;
- paired base-vs-head comparison + gates + a GitHub check with links to per-case traces;
- single workspace per customer, API keys + runner tokens (OIDC can follow for the first pilots).

**Not in the smallest product:**
- the improvement agent;
- the autonomous loop;
- code PRs;
- version monitors;
- hosted runners.

**Validation before building beyond the proof of concept** (owner to run; criteria proposed):
- 5–10 interviews with teams running agents in production, asking how they test changes today and what broke last.
- Positive signal:
  - at least 3 teams commit to a design-partner pilot on a real agent;
  - at least 2 of those agents have write/irreversible tools (the side-effect problem is our differentiator);
  - at least 1 team agrees to run the runner in CI.
- Negative signal: teams evaluate only prompts, not tool-using agents, or are satisfied with their existing tool's CI
  evaluation. In that case, reconsider positioning before Phase 3.

---

## 4. Roadmap reorganization (AD-11)

Goal: the first end-to-end **external-agent evaluation** demo happens as early as possible, without skipping
foundations that are expensive to retrofit.

| Old order | Proposed order | Change |
|---|---|---|
| M1 CI, containers, worker split | **M1** CI, containers, worker split, data-honesty fixes | unchanged |
| — | **M1-P** runner proof of concept (parallel to M1; examples-only; no server changes) | new; demo of real external-agent evaluation in about a week |
| M2 tenancy + OIDC | **M2** runner MVP: manifest v0, runner CLI, results upload API, declarative evaluators, paired base-vs-head, results UI | moved up from M5/M6 → **first end-to-end external-agent evaluation demo** |
| M3–M4 OTLP, partitioning | **M3** workspaces + RLS + API-key/runner-token scoping (OIDC follows) | tenancy before any external pilot |
| M5–M6 runner, evaluators | **M4** Agent CI GitHub check → **design-partner pilot** | moved up from M7 |
| M7 Agent CI | **M5** OIDC + roles + authenticated audit | |
| M8 diagnosis/proposals | **M6** OTLP receiver, ingest staging, run `config_version`/`model` | moved down |
| M9 orchestrator | **M7** evaluator plugins, built-in agent parity, long-lived pull runner | |
| M10 monitors | **M8** partitioning, payload offload, unified trace read path | |
| M11 code PRs | **M9** generic diagnosis pack, OpenAI-compatible provider, ChangeSets | |
| M12 hardening | **M10** unified orchestrator (closed loop) · **M11** version monitors · **M12** code-patch PRs · **M13** hardening, hosted-sandbox RFC | |

**Retrofit guard:** every table created in M2 carries `workspace_id` (default `'default'`) from day one, so M3 adds
policies rather than columns.

**What moves later and why it's safe:** OTLP (M6) isn't needed to demonstrate evaluation, because the SDK already
instruments the external agent. Partitioning (M8) is a scale concern; there is no scale yet.

## 5. Decisions specific to M1 (AD-12 – AD-14)

**AD-12: M1 has no schema migrations.** Both data-honesty fixes are computed on read. This keeps M1 free of
migration risk.

**AD-13 mandatory constraints** (added 2026-11-17, from review). If AD-13 is implemented in PR-3, it must:
1. be honoured **only** when `auth_mode=local`; token mode ignores it entirely;
2. be empty by default, so source-mode behaviour is unchanged;
3. never be set by any production configuration or image default. It is set only in the development compose
   profile, whose published ports bind to `127.0.0.1`;
4. log a warning at startup whenever it is non-empty;
5. have tests proving all of the above (default rejects non-loopback; token mode unaffected; invalid CIDR rejected).

Multi-tenant or internet-facing deployments require real authentication and authorization (M3 workspace scoping, M5
OIDC + roles). `local` mode, with or without trusted networks, is not a deployment mode for them.

**AD-13: development-only trusted networks.** In `local` mode the API accepts only loopback clients
(`backend/app/v3/auth.py`, `LOOPBACK`), and the UI sends no credentials (`frontend/lib/api.ts`). Inside Docker the
API sees the web container's IP, so every request would get 403. Options:

| Option | Verdict |
|---|---|
| **`AGENTTRACE_LOCAL_TRUSTED_CIDRS`** (empty by default, so current behaviour is unchanged), set by the compose file to the compose network, with published ports bound to `127.0.0.1` | recommended; documented as development-only; removed or ignored once session auth exists (M5) |
| Token mode in compose | the UI cannot send tokens today; would need a UI auth change, which belongs in M5 |
| Run containers with host networking | not portable (Docker Desktop on macOS), hides real networking problems |

**AD-14: pin the CI dependency set.** `backend/pyproject.toml` uses lower bounds only (`fastapi>=0.115`, …). An
unpinned CI breaks on upstream releases, unrelated to our changes. Proposal:
- generate `backend/constraints.txt` from the verified local environment;
- use it in CI and in the Docker image;
- refresh it deliberately in its own PR.

This pins versions without changing which dependencies the project has.
