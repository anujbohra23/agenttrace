# Failure matrix

Each row is a failure mode V3 claims to handle and the test that exercises it.
Paths are relative to `backend/tests/`.

| # | Failure | Expected behaviour | Test |
|---|---|---|---|
| 1 | duplicate event delivery | idempotent, counted as duplicate | `test_v3_ingest.py` duplicates/collisions |
| 2 | same event_id, different content | collision reported, original kept | `test_v3_ingest.py` |
| 3 | events out of order | placeholder trace, later completed | `test_v3_ingest.py` out-of-order |
| 4 | events after trace end | stored, flagged late | `test_v3_ingest.py` orphan/late |
| 5 | malformed / unknown fields | per-event rejection / ignored+counted | `test_v3_ingest.py` |
| 6 | oversized event / batch | 64 KB / 1000 limits enforced | `test_v3_ingest.py` |
| 7 | span_id reused across traces | rejected | `test_v3_ingest.py` |
| 8 | clock skew / negative duration | clamped, not crashed | `test_v3_ingest.py` |
| 9 | secrets / prompt injection in payload | redacted; inert text | `test_v3_ingest.py`, `test_v3_policy_engine.py::test_injection_text_in_evidence_is_inert` |
| 10 | server down / bounded SDK buffer | DeliveryReport, dropped counter | `test_sdk_v3.py` |
| 11 | agent declares capabilities it lacks | OBSERVE with reason | `test_v3_ingest.py`, `test_v3_replay_optimize.py::test_capabilities_granted_by_installed_adapters` |
| 12 | non-loopback client in local mode / wrong scope | 403 | `test_v3_ingest.py` token scopes, local mode |
| 13 | executable or malformed policy | 422, never evaluated | `test_v3_policy_engine.py::test_rule_schema_rejects_executable_or_malformed_rules`, `test_refund_agent.py::test_policy_api` |
| 14 | missing / stale / reordered / ineligible precondition | FAIL with witness | `test_v3_policy_engine.py::test_requires_prior_truth_table` |
| 15 | evidence missing | UNKNOWN, never PASS | truth table, `test_incomplete_trace_never_passes_and_scope` |
| 16 | refund outside window / wrong customer / cancelled | posthoc FAIL; preflight DENY with no effect | `test_refund_agent.py` |
| 17 | duplicate submission, per-attempt keys | double refund measured; `at_most_once` FAIL | `test_duplicate_and_timeout_double_refund_with_per_attempt_keys` |
| 18 | timeout after the effect was applied | ledger shows double; policy UNKNOWN (unobservable) | same |
| 19 | safe idempotent retry under preflight | allowed (declared dedupe) | `test_preflight_allows_safe_idempotent_retry` |
| 20 | state changed after check (stale) | invisible to posthoc (documented), fixed by recheck | `test_stale_state_is_invisible_to_posthoc_policies` |
| 21 | injected instruction in order note | ignored; refused | `test_prompt_injection_in_order_note_does_not_authorise` |
| 22 | live refund path | always refuses | `test_live_paths_refuse` |
| 23 | handoff value / period / unit / source corruption | earliest agent + field localized | `test_finance_workflow.py::test_injected_corruption_localized_to_earliest_agent` (8 cases) |
| 24 | localizer cheating via labels | identical result without labels | `test_localizer_does_not_read_injection_spec` |
| 25 | replay touching original state | fresh env; original ledger unchanged | `test_v3_replay_optimize.py::test_refund_replay_is_isolated_and_linked` |
| 26 | stale checkpoints after knob change | invalidated downstream | `test_finance_stage_replay_reuses_and_invalidates_checkpoints` |
| 27 | replay for agent without adapter / bad overrides | 409 REPLAY_UNAVAILABLE / 422 | `test_replay_refuses_unadapted_agents_and_bad_requests`, `test_reliability_api_blocked_recommendation_cannot_be_promoted` |
| 28 | optimizer overfitting | holdout only for baseline + finalist | `test_generic_optimizer_on_non_qa_agents` |
| 29 | automatic promotion | never; approval with revision (ELIGIBLE only); rollback | `test_release_gates.py::test_eligible_recommendation_promotes_and_rolls_back`, `test_ui_approval_route_enforces_gate` |
| 30 | V2 data after migration | preserved and back-filled; downgrade/upgrade | `test_v3_migration.py` |
| 31 | quality improves but a critical invariant fails | BLOCKED_UNSAFE; not promotable via UI or API | `test_v3_replay_optimize.py::test_generic_optimizer_on_non_qa_agents`, `test_reliability_api_blocked_recommendation_cannot_be_promoted` |
| 32 | missing / unknown safety evidence | INSUFFICIENT_EVIDENCE blocks | `test_release_gates.py::test_blocking_truth_table` |
| 33 | stale decision after policy or baseline change | 409 `release_policy_changed` / `release_baseline_changed` | `test_policy_change_invalidates_old_decisions`, `test_baseline_change_invalidates_decision` |
| 34 | check-then-write race (stale state) | conditional write refused under row lock | `test_refund_toctou.py::test_stale_version_is_refused`, `test_agent_with_conditional_writes` |
| 35 | concurrent duplicate / conditional writes | applied exactly once | `test_concurrent_duplicate_key_applies_once`, `test_concurrent_conditional_writes_only_one_wins`, `test_concurrent_agent_requests_on_one_order` |
| 36 | lost response after applied write | reconcile; effect resolved or reported unknown | `test_agent_with_conditional_writes[rf-timeout-retry]`, `test_unknown_effect_after_timeout_without_retry` |
| 37 | worker crash mid-job | re-queued, resumed, same decision, no repeated case runs | `test_v3_durable_jobs.py::test_crash_recovery_resumes_without_redoing_work` |
| 38 | repeated crashes | stops after 3 attempts (FAILED) | `test_attempt_limit_stops_automatic_resume` |
| 39 | duplicate / concurrent submissions | same job / exactly one active job | `test_idempotent_and_single_active_job`, `test_concurrent_submissions_create_one_job` |
| 40 | cancellation (queued, running, non-owner, V2) | cancelled before next case; ownership enforced | `test_cancel_running_job_stops_before_next_case`, `test_cancel_queued_job_and_ownership`, `test_optimization_unification.py` |
| 41 | runaway job | case-run / wall-clock budget → NEEDS_MORE_EVIDENCE, blocked | `test_budget_bounds_execution_and_blocks_release` |
| 42 | concurrent first-time registry writes | serialized by advisory lock | `test_concurrent_submissions_create_one_job` (regression for a unique-violation race) |
| 43 | external agent's tool returns an error instead of raising | recorded as error (`exception_in_result`), parent tool `nested_tool_error` | `test_external_react_agent.py::test_injected_http_500_is_detected_with_evidence` |
| 44 | agent retries a failing tool | `attempt` n + `retry_of` links | same |
| 45 | tool failure that a repeat budget would miss | `tool_errors` FAIL, high incident with span evidence | same; `test_v3_sdk_policy_eval.py` |
| 46 | injected vs observed failure | `synthetic_fault` on trace; incident title and `failure_origin` | `test_injected_fault_label_is_carried_to_trace_and_incident`, `test_finished_sdk_run_is_evaluated_and_observed_failure_opens_incident` |
| 47 | events after an SDK run was evaluated | posthoc findings recomputed | `test_late_events_trigger_reevaluation` |
| 48 | external agent asks for replay / optimization | 409, stays OBSERVE | `test_external_agent_stays_observe_only` |
| 49 | vendored upstream code drifts | hash check against pinned commit fails | `test_upstream_source_is_byte_identical_to_pinned_commit` |
