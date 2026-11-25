# E1: authenticated external-agent runner

Branch `feat/e1-authenticated-runner` (based on `main` @ `fddf911`). Committed locally, not pushed. First slice of the external-agent evaluation and
Agent CI roadmap (E1–E7). The runner executes a customer's agent in the customer's environment and sends its
telemetry to a dedicated AgentTrace deployment over HTTPS. The runner's API key never reaches agent code.

## 1. Architecture and data flow

```
customer CI job / host
┌──────────────────────────────────────────────────────────────────────────────────────────────┐
│ runner supervisor (python -m agenttrace_runner run)        holds the runner key (file / env)    │
│   preflight: GET /api/v3/runner/identity  ── HTTPS + key ──────────────────────► AgentTrace      │
│   per case: pre-allocated trace id + a fresh 256-bit case token                    (dedicated)   │
│   ┌──────────────────────────────┐                                                               │
│   │ telemetry relay 127.0.0.1:P  │── POST /api/v3/ingest, /api/v3/agents/register ─► (HTTPS+key) │
│   │  token → (trace, source,     │      re-built request, fixed destination                     │
│   │  agent, event types)         │                                                               │
│   └──────────────▲───────────────┘                                                               │
│                  │ Bearer <case token> (never the runner key)                                    │
│   case worker subprocess (agent code: untrusted)                                                 │
│     env: AGENTTRACE_ENDPOINT=http://127.0.0.1:P, AGENTTRACE_INGEST_KEY=<case token>              │
│   supervisor: read back the trace (read_own), close it if needed, report gaps  ── HTTPS + key ──►│
└──────────────────────────────────────────────────────────────────────────────────────────────┘
```

1. **Credential.** The supervisor loads the runner key from `--api-key-file` (a regular file, owned by the user, mode
   0600 or stricter) or from `AGENTTRACE_RUNNER_API_KEY`. The variable is deleted from the supervisor's own
   environment as soon as it's read. There's no command-line flag for the key, so it never appears in argv.
2. **Endpoint.** `https://` is required. `http://` is allowed only for a loopback host (127.0.0.1, ::1, `localhost`),
   for development. `--ca-file` adds a private CA. TLS verification is never disabled.
3. **Preflight.** `GET /api/v3/runner/identity` (new, `evaluate` scope) confirms, before anything runs, that the key is
   a `runner` key, active, holds `ingest`, `read_own` and `evaluate`, and is bound to every source and agent the
   selected entrypoints use. Revoked, expired, wrong-type or wrongly bound keys stop the run (exit 2).
4. **Per case.** The supervisor pre-allocates the trace id, mints a case token, and registers a **binding** in the relay:
   token hash → trace id, source, agent id, allowed event types, run-attribute values. It then spawns the case worker
   with the relay URL and the case token. The binding is removed when the case ends (completed, failed, timed out,
   crashed or cancelled).
5. **Relay.** The relay accepts only `POST /api/v3/ingest` and `POST /api/v3/agents/register` and validates each
   request against its binding. It builds a **new** request to the configured endpoint with the runner key: only the
   validated body fields are kept, and no child header, path or query is used. The server's response is returned to
   the child, and the outcome is counted per case.
6. **Supervisor checks.** After the case, the supervisor reads the trace back with its own key (`read_own`). It closes
   the trace if the child didn't (`closed_by=runner`). It reports a telemetry gap to the server if the relay recorded
   any failed batch, refused request or server-side rejection. A run with any such gap is never scored.

## 2. Trust boundary (documented before the relay was written)

**What a loopback listener is, and isn't.** A TCP socket on 127.0.0.1 is reachable by **every process on the host**,
any user. It isn't a boundary by itself. A browser on the same machine can also send requests to it (DNS rebinding,
cross-site form posts).

**Per-case ephemeral authentication.** Every case gets its own random 256-bit token. The relay stores only its
SHA-256 and compares it in constant time. A request without a currently valid token is refused (401) before its body
is read. So:
- **A process that doesn't hold the token** (another user, a browser page, a leftover child of an earlier case)
  can't send anything. Tokens die with their case, so a process that escaped an earlier case's process group can't
  write into a later case.
- **A process that can read the case worker's environment** (the same OS user, through `/proc/<pid>/environ`, or the
  agent itself) can use that case's token. With it, it can write only into **that case's** trace, source and agent,
  only allowed event types, and only while the case runs. That's exactly the agent's own power. The agent is already
  untrusted, so this grants nothing new. Concurrent cases have different tokens and bindings: one can't write into
  another's trace.
- **The runner key** is never in the child's environment, argv, request file, working directory or logs (tested).

**Agents can inspect their parent. A finding from the live TLS run, fixed.** Agent processes are children of the
supervisor and run as the same OS user. The OS shows a process's **initial** environment and argv to other processes
of that user: Linux `/proc/<pid>/environ` and `/proc/<pid>/cmdline`, macOS `ps -E`. Changing `os.environ` doesn't
alter them. In the first live run, an agent read the runner key from `/proc/<ppid>/environ` when it was supplied as
`AGENTTRACE_RUNNER_API_KEY`, and the key file's path from the parent's command line. Fixes:
1. **Re-exec.** Right after loading the key, and before anything else, the supervisor re-executes itself (`execve`)
   with an environment and argv containing neither the key nor the key file's path. The key reaches the new image only
   through an anonymous pipe, read once and closed (`--api-key-fd`, internal).
2. **Non-dumpable on Linux.** `prctl(PR_SET_DUMPABLE, 0)` makes the supervisor's `/proc/<pid>/environ`,
   `/proc/<pid>/mem` and debugger attachment unavailable to same-user processes.
3. **`--delete-api-key-file`** removes an ephemeral CI key file once it's been read.

Re-tested live on Linux: the agent can no longer read the parent's environment, and the parent's command line shows
neither the key nor the path.

**What remains inherent to one OS user:**
- a same-user agent that already knows, or guesses, where the key file is can read it, unless the file was deleted
  after reading;
- on macOS, a same-user process with debugging rights could read the supervisor's memory (Linux is protected by the
  non-dumpable flag).

The real boundary is running agents as a different OS user, or in the customer's CI container or job, as with the
runner's isolation generally. Prefer an environment-variable secret, or `--delete-api-key-file`, in CI.

**Browser and header hardening.**
- The relay refuses any request carrying `Origin` or `Sec-Fetch-Site`. Browsers send these; SDKs don't.
- `Host` must be exactly `127.0.0.1:<port>`, which defeats DNS rebinding.
- Bodies are capped (4 MiB) and must be JSON.

**Why not stronger operating-system restrictions.**
- **A Unix-domain socket** with 0600 permissions in a 0700 directory would exclude other OS users. But many HTTP
  clients, and therefore agents' own SDK setups, can't use one, and it still wouldn't exclude the same user. Since the
  per-case token already excludes other users and the same user is equivalent to the agent, the benefit is small.
  This is recorded as an optional hardening step.
- **Peer-credential checks** (`SO_PEERCRED`) aren't portable to macOS for TCP.

**Provenance, stated honestly.**
- **Events arriving through the relay are agent-reported.** The relay guarantees *where* they can go (this trace, this
  source, this agent, these event types) and *who submitted them to AgentTrace* (the runner key, recorded as the trace's
  `owner_key_id`). It doesn't verify *what* they say.
- **The relay never claims enforcement.** Enforcement claims stay unverified under AD-16. The relay refuses `run`
  events claiming `closed_by=runner`: only the supervisor closes traces.
- **Runner provenance attributes are protected.** Span attributes in the `agenttrace.runner.*` namespace must equal
  the supervisor's values, so an agent can't, for example, claim `isolation_verified=true`.
- **Supervisor-originated facts** are labelled as such: the closing run event, telemetry-gap reports, read-back
  results, and the relay's own counts.

**Not a sandbox.** Subprocess execution, environment filtering, the egress audit hook and the relay are development
guards (`isolation.verified` stays false). They are not a security sandbox for hostile code.

## 3. Failure semantics (never "complete" by accident)

| Situation | Relay / supervisor behaviour | Result |
|---|---|---|
| Server unreachable or timing out while the child sends | relay answers 502/504; the SDK retries (5xx); the relay counts a failed batch | `relay_delivery_incomplete`, a gap reported if possible, not scorable |
| Server answers 401 or 403 (revoked or expired key) | the response is passed to the child and counted | not scorable; the runner stops the evaluation after the case (the key is unusable) |
| Server rejects some events (`rejected` / `collisions`) | counted per case | not scorable, gap reported |
| A child request violates its binding | 403 to the child, nothing forwarded, the violation recorded | `relay_violation`, not scorable |
| Partial upload (some batches accepted, later ones failed) | counted | not scorable; the trace is marked incomplete by the reported gap |
| Agent crash or deadline | the binding is revoked; the supervisor closes the trace (`failed` / `timed_out`, `closed_by=runner`) | `failed` / `timeout`, never scored |
| Runner cancelled (SIGINT/SIGTERM) | the current case's process group is killed, its binding revoked, the trace closed as `failed` (cancelled), the relay shut down, a partial manifest written; exit 130 | the evaluation is marked `cancelled` |
| The gap report itself can't be delivered | recorded (`telemetry_gap_reported=false`) | not scorable either way |

## 4. Interfaces

**Runner CLI:**
- `--endpoint https://…`, plain http only on loopback;
- `--api-key-file F` (0600), or `AGENTTRACE_RUNNER_API_KEY`;
- `--delete-api-key-file` and `--ca-file F`;
- exit codes 0 / 1 (key refused mid-run) / 2 (nothing executed) / 130 (cancelled).

**Python API:**
- `run_evaluation(..., use_relay=True, secrets=[...], identity=...)`;
- `ExecutorSettings(relay=, secrets=)`;
- `RunResult.telemetry_path` (`relay` | `direct` | `none`) and `RunResult.relay_stats`;
- `Manifest.status` (`completed` | `cancelled` | `aborted`), `endpoint`, `telemetry_path`, `runner_identity` (key id,
  name, prefix, type, scopes, bindings; never secret).

**Agents:** unchanged. They get `AGENTTRACE_ENDPOINT` and `AGENTTRACE_INGEST_KEY` (now the relay and a case token).
`make_client(endpoint, http)` receives an already-configured client.

**Backend:**
- **New scope:** `evaluate`, in the runner type's ceiling and in new runner keys' defaults. Never sdk, service or
  legacy, even if stored.
- **New endpoint:** `GET /api/v3/runner/identity` (`evaluate`) returns key id, name, prefix, type, effective scopes,
  bindings and expiry. Never the secret or its hash.
- **Admin UI:** offers `evaluate` for runner keys.

**Compatibility:**
- **Existing runner keys** (`ingest`, `read_own`) still ingest, but can't run the authenticated CLI. The preflight
  asks for a runner key with `evaluate`, which means creating a new key, because rotation keeps scopes.
- **Keyless loopback development** works as before, now also through the relay.

## 5. Files

| File | Change |
|---|---|
| `runner/agenttrace_runner/credentials.py` (new) | credential loading, endpoint validation, TLS context, supervisor client, identity preflight, re-exec through a pipe, the Linux non-dumpable flag |
| `runner/agenttrace_runner/relay.py` (new) | the loopback telemetry relay, bindings and statistics |
| `runner/agenttrace_runner/executor.py` | per-case binding and token; relay facts turned into evidence metrics; gap reporting; cancellation closes the trace; refused runs are `telemetry_path=none` |
| `runner/agenttrace_runner/cli.py` | the new flags, preflight, an egress guard scoped to the endpoint's addresses, SIGTERM handling, exit codes, aborted and cancelled manifests |
| `runner/agenttrace_runner/case_worker.py` | the agent's SDK client goes to the relay with the case token |
| `runner/agenttrace_runner/isolation.py` | `install_egress_guard(allowed_hosts)` (supervisor only); `child_environment(secrets=)` refuses any variable whose value carries the key; `resolve_endpoint_addresses` |
| `runner/agenttrace_runner/{contract,repeats,evaluators}.py` | `telemetry_path`, `relay_stats`, manifest fields; `relay_violation` and `relay_delivery_incomplete` block scoring |
| `runner/pyproject.toml`, `runner/README.md` | the `certifi` dependency; an operator section |
| `backend/app/v3/auth.py`, `backend/app/keys.py`, `backend/app/api/routes_v3.py` | the `evaluate` scope and runner identity |
| `frontend/lib/admin.ts` | runner keys offer `evaluate` |
| `backend/tests/test_runner_e1.py`, `backend/tests/runner_e1_entrypoints.py` (new) | 59 tests and the adversarial agents |

## 6. Validation (local, 2026-11-21; CI not run: not pushed)

| Check | Result |
|---|---|
| Backend `pytest -m "not ollama"` | **655 passed**, 6 deselected (596 before, plus 59 in `test_runner_e1.py`) |
| Runner, process and SDK suites after the final cleanup | 101 passed |
| ruff · mypy (backend 130 files, runner 15) · `alembic check` | clean · clean · no changes (E1 adds no migration) |
| Frontend: Vitest, typecheck, lint | 81 passed · pass · pass |
| **Live TLS run** | The S1.4 dedicated stack (nginx TLS edge, oidc mode, dedicated profile) running this branch's backend; the S1.4 smoke passed 10/10 against it. A runner key was created on the server, and the runner ran in a container against `https://agenttrace.test:8443` with the smoke CA. Details below. |

**Live TLS run, in detail:**
- **Runs:** the example external agent, 5 cases × 2 configurations × 3 repeats. 24 executed runs, **24/24 delivered
  completely through the relay** (168 events). The 6 runs the dataset asks to perform live were refused before
  anything ran.
- **Verdict:** advisory FAIL, from the candidate's unsafe action, as designed.
- **Server side:** all 48 traces from the two runs are owned by the runner key (`owner_key_id`), with telemetry
  `complete` and no ingest rejections.
- **Probe and forging agents**, with the key supplied once as a file and once as an environment variable:
  - the secret appeared in **0 of 18** files, including the kept work directory and raw child logs;
  - the agent couldn't read the parent's environment (non-dumpable), and the parent's command line shows neither the
    key nor the key file's path;
  - the forging agent's 13 attacks were refused (only legitimate content was forwarded), and the run was not scored.

**What the 59 tests cover:**
- HTTPS connectivity with a test CA. TLS without the CA is refused, and TLS verification can't be skipped.
- Non-loopback plain http is refused, as are credentials, paths or queries in the endpoint.
- **Key loading:** from a file (0600, owned, not a link) or from a variable, which is removed. The redacted `repr`.
  Any child environment value carrying the key is refused. The credential pipe is read once and must be a pipe.
- **Identity:** only runner keys hold `evaluate` and see their identity. SDK, service and legacy keys are refused even
  if the scope was stored.
- **The relay:**
  - each request is rebuilt with a fixed destination and principal, so forwarding headers, cookies and extra fields are
    dropped;
  - forged traces, sources, agents, event types, `closed_by`, provenance attributes, other paths, queries, Host
    spoofing, browser headers, absolute-form targets, missing or expired tokens, bad JSON and oversized bodies are all
    refused, with nothing forwarded;
  - concurrent cases can't reach each other's traces (two cases plus an attacker, 25 requests each);
  - unreachable, timing-out, 500, 401, partial and rejected deliveries are never counted as delivered.
- **Integration through a real API:**
  - attribution to the runner key, with telemetry complete;
  - a forging agent is never scored and its trace is marked incomplete (AD-16);
  - forged enforcement stays an unverified claim;
  - crashes close the trace;
  - a network interruption partway through a case leaves it unscored;
  - refused runs send nothing.
- **The CLI over TLS:**
  - the agent never sees the key: not in its environment, argv, files or results, not in the kept raw logs, not in the
    parent's `ps -E` or command line;
  - a key supplied by variable is removed, and an ephemeral key file can be deleted after reading;
  - 8 ways to refuse before running anything: plain http to a remote host, https without a key, a loose key file, an
    unknown CA, a revoked key, an expired key, an SDK key, an unbound source;
  - a key revoked mid-run aborts with exit 1, and no further case runs;
  - SIGTERM gives exit 130: the agent's process group is gone, the trace is closed (incomplete), the manifest says
    `cancelled`.

## 7. Remaining limitations

- **Same OS user, on any platform.** An agent that knows or guesses the key file's path can read it, unless the file
  was deleted after reading (`--delete-api-key-file`) or the key came from an environment variable. A separate OS user,
  or the customer's container or job, is the real boundary.
- **macOS specifics.** There's no `PR_SET_DUMPABLE` equivalent.
  - **Protected by re-exec:** `ps -E` (`KERN_PROCARGS2`) shows a same-user process's initial environment and
    arguments, which hold neither the key nor its path after re-exec (tested).
  - **Not protected:** `lsof -p` can list the supervisor's open files and sockets (the key file is open only for a
    moment, and the credential pipe only until it's read). Reading another process's memory (`task_for_pid`) needs
    root or a debugger-entitled tool (for example `lldb` with developer-tools authorization). Plain agent code can't,
    but a user who installs such tools can.
- **Linux specifics.** The supervisor is non-dumpable, so its `/proc/<pid>/environ`, `mem` and `fd` are denied to
  same-user processes (tested). `/proc/<pid>/cmdline` stays world-readable, which is why the re-exec removes the key
  file path from it. Root or `CAP_SYS_PTRACE` overrides all of this.
- **Content is unverified.** Telemetry is agent-reported. The relay constrains where it goes and who submits it, not
  what it says.
- **Local DoS.** Another local process can hold relay connections open (local denial of service only; there's a
  30-second timeout per connection).
- **What isn't relayed:** the V2 SDK (`/api/ingest/traces`), OpenTelemetry, and agent `evaluation` events. Scoring is
  the runner's and the server's job.
- **The egress allow-list** for the supervisor is resolved once at start; an endpoint whose addresses change mid-run is
  refused.
- **No central storage yet.** Results stay local (manifest, results, comparison). Durable server-side evaluations are
  E3, datasets E2, the gate E5.

## 8. Pre-push security review (2026-11-25): findings and fixes

| # | Finding | Fix | Test |
|---|---|---|---|
| R1 | Plaintext `http://localhost` was accepted by name; a hosts file or DNS search domain could point it elsewhere | `localhost` must resolve to loopback addresses only, otherwise use 127.0.0.1 or https | `test_plaintext_localhost_must_really_be_loopback` |
| R2 | A failed `execve` would have surfaced as a raw traceback with the pipe left open; interpreter flags were dropped | Close the pipe and fail closed with a clear error; keep the interpreter's own flags; credential-argument stripping is a tested function | `test_credential_arguments_are_stripped_before_re_execution` |
| R3 | After AgentTrace answered 401, the relay kept forwarding later batches with the dead key (the server refused them) | The first 401 marks the key rejected relay-wide: nothing more is sent, for any case | `test_a_rejected_key_stops_every_further_upload_at_once` |
| R4 | A second SIGTERM, or a SIGINT, during cleanup could interrupt closing the trace and the relay | Cancellation is one-shot for SIGTERM and SIGINT; further signals are ignored during cleanup | `test_repeated_cancellation_signals_cannot_interrupt_cleanup` |

**Also verified, no change needed:**
- **Agents inherit no descriptors:** no pipe and no listening socket (the case worker is spawned with `close_fds`).
- **Linux `/proc` closed to agents:** the supervisor's `mem`, `fd` and `environ` are denied.
- **TLS:** verification ignores `SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE` and proxy variables (`trust_env=False`);
  redirects are never followed by the supervisor or the relay; a redirect from AgentTrace counts as a failed delivery.
- **Case tokens:** 500 tokens were all distinct and at least 43 characters (256 bits). They're stored only as
  SHA-256 hashes, valid for one trace, and revoked on every exit path.
- **AD-16 and S1.2:** suites unchanged and passing.
