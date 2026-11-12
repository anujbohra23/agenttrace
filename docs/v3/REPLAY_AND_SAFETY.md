# Replay and side-effect safety

## Rules

1. **No live side effects, ever.** The refund agent runs only in environments `sandbox | test | replay | eval`;
   `run_case` refuses anything else, and `LiveRefundService.issue_refund` always raises `LiveEffectsDisabled`.
   No real money moves anywhere in this repository; all customers, orders and companies are fictional.
2. **Fresh environment per run and per replay.** Each refund run creates a `sim_environments` row from a
   named, content-hashed fixture. A replay builds a new environment from the same fixture and checks the hash
   against the original run's environment; a mismatch is reported as a warning, never hidden.
3. **Attempted is not applied.** Every write attempt is logged in `sim_effect_attempts` with its outcome
   (`applied`, `duplicate_ignored`, `blocked_by_policy`, `timeout_applied`). Tool-call events carry both
   `attempted` and `applied_effect` (which may be `null` = unknown, e.g. after a timeout).
4. **Only trusted code replays.** Replay and optimizer adapters are installed from repository code
   (`app/v3/adapters_install.py`). Nothing in a trace, an SDK registration or an LLM output can add an adapter,
   choose a module, or run a command. Unknown override keys are rejected (`extra="forbid"`, 422).
5. **Agents without adapters get `409 REPLAY_UNAVAILABLE`** with the reason, e.g. SDK agents such as
   `inventory_agent`.

## Checkpoints and invalidation

A `ReplaySpec` lists an agent's ordered stages, which stage each knob affects, and which handoff schema
checkpoints each stage. For the finance workflow:

| Stage | Knobs | Checkpoint |
|---|---|---|
| fin_researcher | period_match, unit_mode, prefer_latest_source | `revenue_figures.v1` |
| fin_analyst | unit_handling, abstain_on_missing_units | `growth.v1` |
| fin_writer | writer_precision | — |

The replay starts at the earliest of (requested start stage, stages affected by changed knobs). Every stage
from there on is re-executed (fan-out: all downstream checkpoints are invalid); earlier stages reuse the
recorded handoffs, which are re-emitted with `replayed_from_checkpoint:<handoff id>`. If a checkpoint is
missing, replay falls back to the earliest missing stage and says so. Tested behaviours:

* analyst-only knob change → researcher reused, analyst + writer re-run;
* researcher knob change with `from_stage=fin_writer` → full replay from the researcher;
* writer-only replay without changes → both checkpoints reused and the original (wrong) result reproduced;
* replaying downstream of a corrupted researcher checkpoint still localizes the root cause to the researcher.

Every replay trace has `environment=replay` and a `trace_links` row `replay_of` → the source trace.

The refund agent is replayed as a single stage (its state lives in the simulator, so partial resume would not
be faithful).

The V2 research-agent replay modes (reconstruction / full / stage_synthesis) are unchanged.
