# AD-16: server-side enforcement trust and trace integrity

Status: **implemented** on branch `feat/ad16-enforcement-trust` (based on `main` @ `b96af18`). Committed locally,
not pushed, not merged, pending review. Date: 2026-11-19.

## 1. The gaps this closes

| # | Gap (before AD-16) | Consequence |
|---|---|---|
| G1 | Ingest stored a client-supplied `tool_call.enforcement` verbatim, and the UI badged `enforced` as "policy enforced" | any client could make AgentTrace display server-side enforcement it never performed |
| G2 | The HTTP ingest body chose its own `source`; ingest skipped posthoc evaluation for `source == "in_process"` | any HTTP client could impersonate built-in agents and skip policy evaluation and incidents |
| G3 | HTTP clients (V3 and legacy V2 ingest) could add events to traces recorded by AgentTrace's own trusted path | outsiders could pollute the evidence of built-in agent runs |
| G4 | Rejected events were reported back to the client and then forgotten | a policy could PASS on a trace whose violating event had been rejected |
| G5 | V3 ingest never closed spans left running when a run ended; `TIMED_OUT` was unreachable from V3 | runner timeouts and crashes looked like generic failures, with open spans |
| G6 | Re-evaluation after late events **deleted** earlier posthoc findings | findings history was not auditable |

## 2. Design

**Trust comes from the call path, never from request data.**
- `ingest_batch(..., trusted=False)` is the default. Only the server's in-process recorder (`v3/recorder.py`)
  passes `trusted=True`, directly from Python. The HTTP route always passes `trusted=False`.
- Source names matching `^(in_process|agenttrace\.|server:)` are **reserved**. HTTP requests using them are refused
  (422 at request validation), and untrusted callers can't use them at all.
- Every untrusted batch gets posthoc evaluation. Only the trusted path defers to the built-in agents' own runners.
- Untrusted events addressed to a **server-owned trace** (reserved source, or a built-in execution) are refused on
  both the V3 and the legacy V2 path. They are recorded for audit, but do **not** mark that trace incomplete: an
  outsider must not be able to degrade trusted evidence.

**Claimed vs verified enforcement.**
- `tool_calls.enforcement`: the reporter's **claim**, stored verbatim (compatibility and audit).
- `tool_calls.enforcement_verified` / `enforcement_basis` / `gateway_ref`: **server-derived**.
  - **`gateway_verified`:** on the trusted path, the action carries the gateway's own reference, and a current
    server-written preflight finding (`enforced=True`) with that reference exists on the same trace. Its decision
    must be consistent: blocked ⇔ some DENY; otherwise no DENY.
  - **`gateway_mismatch`:** trusted path, but no consistent gateway finding.
  - **`unverified_claim`:** `enforced` was claimed without server verification. This covers every HTTP client,
    including one that copies a real gateway reference (an untrusted `gateway_ref` is discarded and counted as
    `untrusted_gateway_refs_ignored`).
  - **`none`:** nothing was claimed.
- Never derived from a client string, source name, gateway reference or runner-reported effect.
- The UI shows **"policy enforced · verified"** only when `enforcement_verified` is true, and
  **"enforcement claimed · unverified"** for a bare claim.
- Tool-action evidence (`status`, `attempted`, `applied_effect`, `simulated`) is stored exactly as reported and never
  rewritten.

**Telemetry integrity.**
- **`ingest_rejections`** records every refused event (validation, size, collision, apply error) with its trace id
  when readable.
- **`traces.telemetry_status`:** `open` while running; `complete` at a terminal event with no known gaps;
  `incomplete` (sticky) when:
  - an event for the trace was rejected, even before the trace existed;
  - the run was ended by a runner (`closed_by: "runner"`);
  - the reporter declared a gap (metric `agenttrace.telemetry_gap`).

  Reports like these can only **lower** trust. `NULL` = legacy (recorded before AD-16) = unknown.
- **Evaluation:** an incomplete trace sets `Evidence.complete = False`, so the policy engine turns PASS into
  **UNKNOWN** (the message names the gaps). A **FAIL supported by valid evidence stays FAIL**.
- **Terminal events:** a terminal run event (`completed | failed | cancelled | timed_out`) closes spans still running
  as `ERROR/interrupted`, the same as V1. Applied effects stay as reported (unknown stays unknown). `timed_out` maps
  to `TIMED_OUT`.
- **A normally completed run is `complete`.** The runner marks a trace only when it actually closed it (timeout,
  crash, missing end event) or knows telemetry was lost or rejected.

**Auditable re-evaluation.**
- When late events arrive, or a trace becomes known-incomplete after evaluation, current posthoc findings are marked
  `superseded_at` / `superseded_reason`, and new findings are written. **Nothing is deleted.**
- Uniqueness is now "one *current* finding per evaluation key" (a partial unique index).
- Readers (APIs, incidents, the refund runner's release evidence) use current findings. The trace findings API takes
  `include_superseded=true` for audit.
- Gateway (preflight) findings and `release_gate_decisions` are never touched.

**What completeness does not mean.** `complete` means "no known gaps". It cannot prove that an agent, especially a
hostile one, disclosed every action it took. Telemetry comes from the agent's own process.

## 3. Changes

| Area | Change |
|---|---|
| Migration `c7d2a16e4b90` (additive) | `tool_calls.{enforcement_verified, enforcement_basis, gateway_ref}`; `traces.{telemetry_status, telemetry_issues}`; `policy_findings.{superseded_at, superseded_reason}` with `uq_policy_findings_eval` replaced by the partial unique index `uq_policy_findings_current`; new `ingest_rejections`. The backfill classifies tool calls without modifying claims or findings |
| `backend/app/v3/ingest.py` | trusted flag; reserved sources; server-owned trace guard; rejection recording; telemetry status; span closing; `timed_out`; verification; superseding re-evaluation |
| `backend/app/v3/contracts.py` | `RunEvent.status` + `timed_out`; `RunEvent.closed_by`; `ToolCallEvent.gateway_ref` (honoured on the trusted path only) |
| `backend/app/v3/recorder.py` | `trusted=True`; `gateway_ref` passthrough |
| `backend/app/v3/policy/service.py` | completeness includes telemetry; insert targets the current-finding index; UNKNOWN messages name the gaps |
| `backend/app/v3/incidents.py`, `api/routes_v3_policy.py`, `examples/refund_agent/runner.py` | read current findings only; `include_superseded` for audit |
| `backend/app/api/routes_v3.py`, `api/routes_traces.py`, `tracing/queries.py` | reserved-source validation; V2 server-owned guard; new fields exposed |
| `examples/refund_agent/agent.py` | the approved minimal change: pass the gateway reference to the recorder (2 call sites) |
| `sdk/agenttrace_sdk` | `DeliveryReport.rejected_events` and `complete` (additive; `ok` unchanged) |
| `runner/agenttrace_runner` | closes traces with `timed_out`/`failed` + `closed_by="runner"` (legacy fallback for older servers); reports `agenttrace.telemetry_gap`; uses `DeliveryReport.complete` |
| `frontend` | `components/v3/Integrity.tsx` (`EnforcementBadge`, `TelemetryBadge`), used by Causal events and the trace header |

## 4. Migration behaviour on real data (disposable copy of the local dev database)

- The copy was made with `CREATE DATABASE … TEMPLATE agenttrace`. Only the copy was migrated, and it was dropped
  afterwards. The dev database stayed at `a48957aba872`.
- 1,967 tool calls. The hash of all claimed `enforcement` values was identical before the upgrade, after it, and after
  the downgrade. Policy findings: 6,804 before and after.
- **Backfill:**
  - 26 gateway-blocked refund calls → `gateway_verified`;
  - 2 historical *allowed* calls → `unverified_claim`. Before AD-16 the agent didn't record the gateway reference on
    the allowed path, so they can't be verified retroactively. New runs record it.
- `alembic check` passed. Downgrade restored the old schema and `uq_policy_findings_eval` (superseded audit rows,
  of which there were none, would be removed by a downgrade). Upgrading again succeeded.

## 5. Remaining limitations (not closed by AD-16)

- **Untrusted SDK clients aren't authenticated against each other.** In local mode, or with a shared key, any client
  can write to, or mark incomplete, another *SDK* client's trace. Per-key source binding and runner tokens are
  needed (see §6).
- **Telemetry completeness can't prove full disclosure** by a hostile agent.
- **Legacy rows:** historical allowed refund calls stay `unverified_claim`; legacy traces have `telemetry_status`
  NULL (unknown).
- **In-process traces don't track telemetry status.** The trusted recorder raises on any rejection instead.
- **Release decisions aren't re-checked** when telemetry changes later. By design they're immutable, and built-in
  traces are recorded on the trusted path.

## 6. Implications for authenticated runner tokens and result uploads

- **Source binding:** API keys and runner tokens should carry the source names they may write. That enforces source
  ownership per key and closes the cross-client gap above.
- **Runner attestation:** a separate basis (e.g. `runner_attested`, with runner id and version) can be added. It must
  remain distinct from `gateway_verified` and never be displayed as server enforcement.
- **Result uploads:** accept a run result only when the trace is `complete`. Recompute pass/fail from persisted
  evidence, and store runner-reported passes on incomplete traces as "reported, not scorable".
- **Audit:** `ingest_rejections` and `untrusted_gateway_refs_ignored` become per-key signals, revealing runners that
  forge claims or lose telemetry.
