# V3 limitations (honest list)

* **Reference agents are deterministic and synthetic.** The refund agent (rules interpreter by default) and
  the finance workflow make no model calls. They test reliability machinery (policies, provenance, replay,
  optimization), not language-model quality. The refund agent's optional `interpreter="llm"` path is
  untested end to end in V3 and is refused by the in-request run endpoint.
* **Small frozen datasets.** 18 refund scenarios and 15 finance cases (7 base). Paired holdout results on
  3–9 cases show direction, not statistical significance.
* **Optimizer search is bounded, not exhaustive.** Single changes, halving, greedy, and pairs; three-way
  interactions are not searched. Optimizer jobs for deterministic agents run in-request rather than on the
  durable job queue.
* **The research agent was not ported onto the V3 optimizer core**; it keeps the V2 Autopilot pipeline.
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
