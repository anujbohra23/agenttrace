# V3 limitations (honest list)

* **Reference agents are deterministic and synthetic.** The refund agent (rules interpreter by default) and
  the finance workflow make no model calls. They test reliability machinery (policies, provenance, replay,
  optimization), not language-model quality. The refund agent's optional `interpreter="llm"` path is
  untested end to end in V3 and is refused by the in-request run endpoint.
* **Small frozen datasets.** 18 refund scenarios and 15 finance cases (7 base). Paired holdout results on
  3–9 cases show direction, not statistical significance.
* **Optimizer search is bounded, not exhaustive.** Single changes, halving, greedy and pairs; three-way
  interactions are not searched. Selection uses pass counts on the optimization split only, so the optimizer
  cannot discover safety fixes that only holdout cases exercise (it currently produces BLOCKED_UNSAFE for both
  grid agents from their default baselines). The fix is a new dataset version with representative optimization
  cases; it was deliberately not done in place.
* **Unification is partial by design.** The research agent shares job control, events, cancellation, the
  release record and promotion, but its candidate generation, search and replay remain the V2 LangGraph
  pipeline; it has no registered safety invariants (`NOT_DEFINED`) and is not release-gated.
* **Release gates are only as good as their invariants and data.** ELIGIBLE means no violation on 18 (refund)
  or 7 (finance) synthetic cases under the stated policy; it is not a real-world safety guarantee. Counting
  refused attempts as critical violations is a strict default that makes any fast-path configuration ineligible.
* **Durability scope.** Grid jobs auto-resume up to 3 times; V2 research jobs still need a manual resume.
  Progress is polled (1 s), not pushed. Ownership is a recorded actor; local mode has a single user. An
  interrupted case run leaves an orphan sandbox environment row (harmless, not garbage-collected).
* **External LangGraph agent is observation-only.** `examples/external_react_agent` has no replay or optimizer
  adapter. Its search results are synthetic fixture data on loopback, not the web; the real model's
  reaction to a failing tool (retry vs give up) varies between runs. SDK runs report no run-level model or
  config, so the trace header shows "Model: none" / "Config: unknown" (the model is on each LLM span).
  Automatic SDK evaluation runs inside the ingest request; it is cheap and pure, but not queued.
* **Simulator conditional writes model a guarded API.** Real payment providers differ; the default
  (unconditional) path keeps v1 benchmark semantics.
* **Posthoc policies see only recorded evidence.** State changes nobody recorded (stale state after a check)
  are invisible; timeouts make applied effects UNKNOWN.
* **Preflight enforcement covers only calls routed through `PolicyGateway`.** SDK agents get detection, not
  prevention; there is no SDK-side gateway client yet.
* **Lineage checkers are per schema and installed in code.** Handoffs without a checker are shown as
  `unchecked`; the finance checkers know the synthetic corpus format only.
* **Auth is single-workspace.** `local` mode trusts loopback; `actor` on approvals in local mode is
  self-declared. Token mode scopes exist, but there is no user management or SSO.
* **OTel mapping is partial** (a few GenAI attributes); there is no OTLP receiver.
* **Incidents open per run.** Default-config demo runs open many similar incidents; there is no grouping or
  alert routing.
* **Enforcement trust and telemetry integrity (AD-16).**
  - Clients' enforcement values are claims; only server gateway findings verify enforcement.
  - Remaining gaps:
    - SDK clients aren't authenticated against each other, so a client can write to, or mark incomplete, another
      SDK client's trace until per-key source binding exists;
    - telemetry "complete" means no known gaps, not proof of full disclosure;
    - historical allowed refund calls and pre-AD-16 traces stay unverified or unknown.
