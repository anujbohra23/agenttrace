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
| 27 | replay for agent without adapter / bad overrides | 409 REPLAY_UNAVAILABLE / 422 | `test_replay_refuses_unadapted_agents_and_bad_requests`, `test_reliability_api_full_loop` |
| 28 | optimizer overfitting | holdout only for baseline + finalist | `test_generic_optimizer_on_non_qa_agents` |
| 29 | automatic promotion | never; approval with revision; stale revision 409; rollback | `test_reliability_api_full_loop` |
| 30 | V2 data after migration | preserved and back-filled; downgrade/upgrade | `test_v3_migration.py` |
