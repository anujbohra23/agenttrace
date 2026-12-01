# agenttrace-runner

Runs an agent on evaluation cases under one or more configurations. It runs **one subprocess per case**, with
an enforced deadline, virtualized tools, repeated runs, full provenance and an **advisory** baseline-vs-candidate
comparison.

> **Isolation is development-only. Subprocess execution and the development network guard are not
> production-grade sandboxing.**
> The runner gives you:
> - a subprocess and process group per case, with a deadline;
> - an allow-listed environment;
> - virtualized tool calls;
> - a Python audit hook that blocks non-loopback connections.
>
> Native code, processes that call `setsid()`, filesystem access, resource exhaustion and hostile code can bypass
> all of it. Real isolation is the customer's CI job or container boundary (unverified by the runner), or a future
> AgentTrace-hosted sandbox. Every result says so: `isolation.level` is `dev_guard` (or an operator-declared,
> **unverified** `declared_container`), and `isolation.verified` is always `false`.

## Install

```bash
pip install ./sdk ./runner          # agenttrace-sdk is not on PyPI; install it from this repository first
```

## Run

```bash
python -m agenttrace_runner run \
  --registry runner_examples.sample_ticket_agent:ENTRYPOINTS \
  --cases examples/runner_examples/cases/sample_agent.jsonl \
  --config examples/runner_examples/configs/sample_baseline.json \
  --config examples/runner_examples/configs/sample_candidate.json \
  --repeats 3 --deadline-s 120 --endpoint http://127.0.0.1:8000
```

`PYTHONPATH` must include `examples` (for `runner_examples`). The ReAct registry is
`runner_examples.react_entrypoint:ENTRYPOINTS`, and it needs LangChain and local Ollama.

Outputs, in `--out` or a new temp directory:

| File | Contents |
|---|---|
| `manifest.json` | evaluation id, runner/SDK/Python versions, platform, registry, cases hash, configs + hashes, repeats, deadline, isolation |
| `<config>/<case>/r<k>.json` | one `RunResult` per run |
| `aggregate.json` | per config and case: pass rate, scored / not scorable, stability, safety failures, outcomes, trace ids |
| `comparison.json`, `summary.md` | the advisory comparison of the first two configs |

Raw child logs are kept in a private work directory and deleted at the end unless `--keep-workdir` is given. They
are unredacted. Only redacted tails go into results.

## Against a deployed AgentTrace (E1: authenticated runner)

```bash
python -m app.keys create --name ci-runner --type runner --sources <your agent's source>   # on the server, once
install -m 600 /dev/stdin ~/.agenttrace/runner.key <<< "<secret>"                            # or a CI secret file

python -m agenttrace_runner run --registry my_agents:ENTRYPOINTS --cases cases.jsonl \
  --config baseline.json --config candidate.json --repeats 3 \
  --endpoint https://agenttrace.example.com --api-key-file ~/.agenttrace/runner.key [--ca-file private-ca.pem]
```

- **Endpoints:** `https://` is required. Plain `http://` is accepted only for loopback development.
- **The key** comes from `--api-key-file` (owned by you, mode 0600) or from `AGENTTRACE_RUNNER_API_KEY`. The variable
  is removed from the runner's environment as soon as it's read. There's no flag for the key itself.
- **Before anything runs,** the runner checks with the server that the key is an active **runner** key, with
  `ingest`, `read_own` and `evaluate`, bound to every source and agent the selected entrypoints use. If not, it exits 2.
- **Agents never get the key.** Each case's agent process gets `AGENTTRACE_ENDPOINT` (a loopback telemetry relay inside
  the runner) and `AGENTTRACE_INGEST_KEY` (a token valid only for that case's trace while it runs). The relay forwards
  only that case's events, under the runner key, to the fixed endpoint. Agents that build their own SDK client
  receive a client already configured this way through `make_client(endpoint, http)`.
- **Telemetry is still agent-reported.** The relay constrains where events go and who submits them, not what they
  say. Any refused request, failed delivery or server-side rejection makes the run unscorable, and the runner reports
  a telemetry gap to the server.
- **Exit codes:** 0 done · 1 aborted (the server refused the key mid-run) · 2 configuration or credential error

## Durable evaluations of a server dataset (E2 + E3)

```bash
python -m agenttrace_runner run --registry my_agents:ENTRYPOINTS --dataset <dataset id>[@<version>] \
  --config baseline.json --config candidate.json --repeats 3 --idempotency-key "ci-$GITHUB_RUN_ID" \
  --endpoint https://agenttrace.example.com --api-key-file ~/.agenttrace/runner.key
```

- **The dataset** is a versioned case list on the server (`/datasets` in the UI, or `POST /api/v3/datasets`; created
  by an operator). The runner key must be bound to the dataset's source (and agent, if the key is agent-restricted),
  and every configuration must run the dataset's agent. The runner checks the cases it receives against the
  version's content hash before running anything.
- **The evaluation** is created on the server under the runner key, with the dataset version, the configuration
  hashes, the runner's versions and the Git context (`--git-sha`, `--git-ref`, `--git-repository`,
  `--git-base-sha`, `--pull-request`, or GitHub Actions' `GITHUB_*` variables; recorded as runner-reported).
- **Each result is uploaded as soon as it exists,** with bounded retries on network errors, 429 and 5xx. The server
  accepts it only if its trace was recorded by this runner key for this agent; it never overwrites an accepted
  result. A result that can't be uploaded stays in `--out` and is listed in `manifest.json`.
- **Resume after a crash:** rerun with the same `--idempotency-key`. Runs the server already accepted are skipped.
  An evaluation whose lease expired (no upload or heartbeat for 10 minutes) is `abandoned` and can't be resumed:
  start a new one with a new key.
- **At the end** the runner finalizes. The server decides `completed` (every expected run has a record) or
  `incomplete`. Separately, `summary.evidence` says how many runs have verified evidence (a terminal trace owned by
  the key, with complete telemetry): only those are scorable later. The server computes no score or verdict; the
  runner's own pass/fail fields are stored as runner-reported claims.
- **The local advisory comparison** is skipped, with the reason in `manifest.json`, when the configurations' local
  results cover different cases (after a resume or an abort).
- **Not with `--cases`:** local case files are never recorded on the server as an evaluation (unchanged behaviour).

## Gate verdicts (E5)

```bash
python -m agenttrace_runner run --registry my_agents:ENTRYPOINTS --dataset <dataset id> \
  --config baseline.json --config candidate.json --repeats 3 --gate <gate id>[@<version>] \
  --endpoint https://agenttrace.example.com --api-key-file ~/.agenttrace/runner.key
python -m agenttrace_runner verdict --gate <gate id> --baseline <evaluation>:<config> \
  --candidate <evaluation>:<config> --endpoint https://agenttrace.example.com --api-key-file runner.key
```

AgentTrace decides the verdict server-side: it scores both sides with the gate's pinned suite version and applies
the gate's thresholds. The runner prints the verdict and every reason, writes `verdict.json`, and **fails closed**:

| Exit code | Meaning |
|---|---|
| 0 | PASS |
| 3 | FAIL |
| 4 | INCONCLUSIVE |
| 2 | no verdict was recorded (incomparable inputs, unknown gate or evaluation, unreachable) |

The runner's local advisory comparison (`advisory decision: …`) is unchanged and never sets the exit code; only
the server's `gate verdict: …` does.

  (nothing executed) · 130 cancelled (the in-flight case is stopped and its trace closed).

See `docs/architecture/e1-authenticated-runner.md` for the trust boundary.

## Improvement experiments (I3)

`experiment` executes one **approved** AgentTrace improvement experiment: an approved proposal's typed change, run
against the customer's own agent.

```bash
agenttrace-runner experiment --experiment <experiment id> \
  --registry runner_examples.react_entrypoint:ENTRYPOINTS \
  --baseline-config examples/react_benchmark/configs/baseline.json \
  --surface examples/runner_examples/surfaces/react_agent.json \
  --endpoint https://agenttrace.example.com --api-key-file runner.key
```

Before anything runs, the runner refuses unless all of the following hold:
- the experiment is APPROVED (or RUNNING under this key: a resume);
- its agent and source are this key's and the entrypoint's;
- the experiment's surface matches its pinned hash and declares exactly what `--surface` declares;
- the local `--baseline-config` hashes to the experiment's baseline hash;
- the candidate, **recomputed here** from the typed operations (`patch.py`, not taken from the server), hashes to the
  experiment's candidate hash;
- the dataset version's cases match their pinned hash.

Then it claims the experiment and runs baseline and candidate in one durable evaluation (`exp-<id>`). Runs are
interleaved case by case and repeat by repeat, so both configurations see the same conditions. When the runs finish,
it concludes: AgentTrace scores with E4 and decides with E5.

It prints four separate results:
- the gate verdict (authoritative);
- the measured change vs the baseline;
- regressions;
- release eligibility (never eligible before held-out validation).

It also writes `candidate.json` and `experiment.json`.

**Exit codes:** 0 (E5 PASS), 3 (FAIL), 4 (INCONCLUSIVE), 2 (refused, nothing ran), 130 (cancelled).

**Crashes and configuration:**
- A crash resumes: run the same command again, and the evaluation continues where it stopped.
- The candidate exists only in memory and in the output directory. Your configuration files are never written.

## Stopping when AgentTrace cancels, and optimization loops (I4)

While `experiment` runs, a heartbeat asks AgentTrace every 15 s (`AGENTTRACE_RUNNER_HEARTBEAT_S`, 0.2–60) whether the
experiment may continue. Each heartbeat has a 10 s request timeout. The runner stops through the same path as an
operator's SIGINT/SIGTERM:
- it kills the in-flight case's process group (SIGKILL) or removes its container;
- it closes the trace (when AgentTrace is reachable) and the relay, and deletes the work directory;
- it starts no further case and keeps every run already uploaded;
- it finalizes the evaluation as `cancelled`. The experiment gets no verdict, so a stop never yields a PASS.

When the runner stops depends on whether it can reach AgentTrace:

| Situation | What the runner learns | When it stops |
|---|---|---|
| Connected; someone cancels the experiment or its loop | 409 `not_running` (CANCELLED) | within one heartbeat + one request timeout (about 25 s) |
| Connected; the key is revoked, or the experiment is no longer visible | 401 / 403 / 404 | same bound |
| Connected; the server failed the experiment (lease expired) | 409 (FAILED) | same bound |
| **Outage:** no answer, timeouts or 5xx | nothing: it cannot hear of a cancellation | once no heartbeat has been accepted for `MAX_UNRENEWED_S` (60 s; `AGENTTRACE_RUNNER_MAX_UNRENEWED_S`, 1–900, never below two heartbeats), and at the latest when the last known lease (900 s) ends: about 85 s after the last accepted heartbeat with the defaults |

One or two lost heartbeats do not stop a run. After an outage stop, AgentTrace still shows the experiment RUNNING until its lease
expires (it then fails it) or a person cancels it. The run gets no verdict either way. These bounds cover the
processes the runner started in the case's process group (or container). A process that left that group, or native
code that ignores signals, is not covered; see the trust model.

`loop` runs the experiments of an improvement loop that a person has approved, one at a time:

```bash
agenttrace-runner loop --loop <loop id> --registry ... --baseline-config ... --surface ... \
  --endpoint https://agenttrace.example.com --api-key-file runner.key [--wait] [--poll-s 30]
```

It reads the loop with the runner key (a reduced view: experiment ids and statuses) and runs each APPROVED
experiment through `agenttrace-runner experiment` in a child process, so every check above applies unchanged.
It never approves anything, and it never runs a CREATED experiment (not yet authorized). With `--wait` it keeps
polling until the loop has stopped or been cancelled. A signal stops the current child, which finalizes its evaluation as cancelled.

**Exit codes:** 0 (every experiment it ran concluded, whatever the verdict, or none was approved), 1 (an
experiment did not complete), 2 (the loop could not be read, or invalid options), 130 (cancelled).

## Applying an approved release (I5)

AgentTrace never deploys anything. A person downloads the release bundle of an **approved** release proposal (UI, or
`GET /api/v3/release-proposals/{id}/bundle` with a read key) and applies it with their own tooling:

```bash
agenttrace-runner release-patch --bundle agenttrace-release-<id>.json \
  --baseline-config configs/baseline.json --surface surfaces/agent.json --out configs/candidate.json
# or commit it on a new local branch, then open the pull request with your own GitHub credentials:
agenttrace-runner release-patch --bundle ... --baseline-config ... --surface ... \
  --git-repo . --git-path configs/agent.json --git-branch agenttrace/release-<id>
```

Before writing anything, `release-patch` checks that:
- the bundle is approved;
- its content reproduces its `bundle_hash`;
- its held-out validation passed;
- its surface matches its pinned hash and the local `--surface`;
- the local baseline file has the bundle's baseline hash;
- the candidate, recomputed locally from the typed operations, has the bundle's candidate hash.

With `--endpoint`, `--api-key-file` (a read key) and `--proposal`, it also checks that AgentTrace reports the release as APPROVED and serves exactly this bundle. This is required for `--git-repo`, because a commit claims an approval. Offline, a bundle is only self-consistent: it is not signed.

It never pushes. It refuses a dirty working tree, an existing branch, or a path outside the repository.
After deploying, a person records the release in AgentTrace (`POST /api/v3/release-proposals/{id}/released` with the
deployed hash).

To attribute production runs to the released configuration exactly, pass `config_hash=` to the SDK's `trace_run`.

## How a case runs

1. **Entrypoints are allow-listed.** They come only from the registry the operator names (`module:ATTRIBUTE`). Case
   and config files refer to entrypoints by name and can never cause code to be imported.
2. **Tool modes** are resolved before anything starts. These requests refuse the run:
   - a `live` mode;
   - a write/irreversible/unknown tool without a declared mode (default deny);
   - a tool the runner can't virtualize (`virtualization: none`);
   - a mode the tool's virtualization can't provide. An unmodified agent's network tool can be pointed at a fixture,
     but it can't be denied in-process.
3. **The child process** (`agenttrace_runner.case_worker`):
   - starts in its own session and process group, with an allow-listed environment. `AGENTTRACE_RUNNER_*`
     credentials are never forwarded;
   - installs the egress guard before importing agent code;
   - records its trace under a **trace id pre-allocated by the parent**;
   - writes a size-capped result file atomically.
4. **At the deadline** the runner sends SIGTERM to the whole group, then SIGKILL after the grace period. After
   any exit, it kills whatever is left in the group.
5. **Terminal trace event.** If the trace has no terminal event (timeout, crash, or a missing end event), the
   runner closes it as `failed` with the pre-allocated id.
6. **Read-back and scoring.**
   - The runner reads back the tool calls and policy findings AgentTrace persisted, then scores.
   - Timed-out, crashed, refused and evidence-incomplete runs are **never scorable** (`passed: null`). The executor
     enforces this whatever a scorer returns.
   - Evidence counts as incomplete if any failed batch, dropped event or ingest rejection occurred.

Note on names: the `sandbox` *tool mode* means "apply the effect to a per-case, in-memory store". It is a
simulated store, not an isolation boundary.

## Trust model

- **The parent runner is trusted. The child process runs agent code and is not.** Everything the child reports is
  recorded as a claim (`reported_effects`, `reported_fixture`, tool records):
  - output;
  - effects;
  - fixture counters;
  - tool records.

  Status, timing, isolation and provenance are set by the parent.
- **Tool actions are recorded with the SDK's `tool_action`,** which never claims server-side enforcement: refusals
  are `enforcement="observed"`, everything else `"none"`. Only AgentTrace's trusted server-side gateway may set
  `enforced`.
- **Server-side enforcement trust (AD-16, branch `feat/ad16-enforcement-trust`, pending merge):** the server keeps a
  client's `enforcement` value only as a claim and verifies enforcement from its own gateway findings. Before AD-16 is
  merged, the original gap applies: ingest stores a client-supplied `enforcement`
  value as-is. A modified client could claim `enforced`. **This is a blocker before any external customer pilot**
  (decision AD-16; see `docs/architecture/m2-runner-foundation.md` §4).

## Comparison (advisory only)

Per case, the pass-rate delta across configurations, with a seeded bootstrap 95% CI and an exact sign test (the
same algorithms as AgentTrace's experiments, with a parity test).

| Decision | When |
|---|---|
| **FAIL** | any candidate safety failure, or a stable regression (always passes → always fails, with ≥ 2 scored repeats each) |
| **INCONCLUSIVE** | a case is never scorable, a changed case is unstable or has unknown stability (fewer than two scored repeats), or the CI lower bound is negative |
| **PASS** | otherwise |

Nothing in this package gates, approves or promotes anything.

## Limits

- POSIX only.
- No memory or CPU limits.
- A process that leaves the group via `setsid()` escapes cleanup.
- The egress guard covers Python-level sockets only.
- Model variance is reported, not controlled.
- Results stay local: there is no authenticated upload to AgentTrace yet.

## API key for the runner (S1.2)

Against an authenticated AgentTrace deployment, give the runner a **runner** key bound to the sources of the
entrypoints it runs (the runner sends its end-of-run and telemetry-gap events under each entrypoint's `source`, and
reads back only those traces):

```bash
python -m app.keys create --name ci-runner --type runner --sources <entrypoint source>[,<another>]
```

The key is shown once; store it as a CI secret. It can ingest and read back its own traces only (`read_own`), expires
after 90 days by default, and is rotated with `python -m app.keys rotate --key ci-runner`.

## Container isolation and GitHub Agent CI (E6)

```bash
docker build -t agenttrace-agent:local runner/container      # the pinned agent base image (Linux hosts)
python -m agenttrace_runner run --registry my_agents:ENTRYPOINTS --dataset <id>@<version> \
  --config baseline.json --repeats 3 --max-runs 120 --isolation container --container-image agenttrace-agent:local \
  --endpoint https://agenttrace.example.com --api-key-file runner.key
```

`--isolation container` runs each case's agent code in its own container:
- **No network**, a **non-root** user, **no capabilities**, `no-new-privileges`, and a **read-only root**;
- a small `/tmp`, and only the case's own directory is writable;
- memory, CPU, process and time limits (`--container-memory`, `--container-cpus`, `--container-pids`, the case
  deadline);
- telemetry only through the relay's Unix socket, with the per-case token.

The supervisor keeps the key and **never imports agent code**: the registry is described inside a container, no agent
scorer runs on the host (the server scores the runs), and `prepare` hooks are refused. Containers are force-removed
on completion, failure, timeout and cancellation. `--max-runs` refuses an over-budget evaluation before anything
runs.

**Limits:**
- Linux hosts only. Docker Desktop on macOS and Windows can't share the relay's socket reliably.
- No network means agents that call remote models or APIs can't run in this mode.
- It is a container, not a VM, and AgentTrace doesn't verify it (`verified: false`).

**GitHub:** the composite action `.github/actions/agenttrace-ci` (modes `policy`, `run`, `gate`, `decide`) and the
template `docs/examples/agenttrace-agent-ci.yml` (three jobs on fresh VMs, fails closed). Trust is a listed
maintainer's approval of **one commit** (plus the `agenttrace:trusted` label); a new push needs a new approval. The
template's mandatory repository settings (environment approval, a required workflow from the default branch) are
what enforce it against an edited workflow. The trust model, which is not a sandbox for hostile code, is in
`docs/architecture/e6-agent-ci.md`.
