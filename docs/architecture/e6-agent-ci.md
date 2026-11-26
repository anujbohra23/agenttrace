# E6: GitHub Agent CI (Option A: trusted pull requests only)

Branch `feat/e6-agent-ci` (on `main` @ `7fd68c9`). This document was written **before** the implementation. It
defines the trust model the code must enforce.

## 1. Trust boundary (read this first)

AgentTrace Agent CI evaluates **trusted** pull-request code. It is **not a sandbox for hostile code**, and it makes
no such claim.

**What the PR's code controls:**
- the agent's behaviour;
- its outputs;
- its telemetry content.

Evidence is agent-reported (E3/E4). A malicious candidate can shape what it reports, so a verdict on untrusted code is a
quality signal, never a security control.

**What must not be reachable from the PR's code,** under the tested boundary:
- the runner's AgentTrace key;
- the GitHub token;
- repository and workspace secrets;
- the baseline's recorded evidence;
- the host's privileged services.

**Why a boundary is needed at all:**
- On GitHub-hosted runners the job user has passwordless `sudo`, so the E1 process protections (environment
  stripping, per-case relay tokens, a non-dumpable supervisor) can't stop deliberately malicious code running as
  that user.
- So under `--isolation container` the agent runs in a container (§4). The key stays in the supervisor on the host.
- Even so, a container is not a VM. Kernel or container-runtime escapes are out of scope.

## 2. Trusted-code policy: a maintainer's decision about one commit

Trust is never granted to a branch, a label or a pull request: only to **one commit**, by a person on an admin-managed
list (`AGENTTRACE_TRUSTED_MAINTAINERS`, a repository variable that pull-request code cannot change; empty means
nobody). The `policy` job runs no PR code. It evaluates the PR's current head commit only when **all** of these hold:

1. **The event is `pull_request` or `pull_request_review`.** `pull_request_target` is refused, and the workflows
   never use it. A listed maintainer's `workflow_dispatch` on a commit they chose is the other path, and the only one
   a solo maintainer has, because GitHub doesn't let you approve your own PR.
2. **Same repository.** Forks get no secrets and never reach the evaluation jobs.
3. **The `agenttrace:trusted` label is on the PR** (an explicit opt-in; removing it stops further evaluations).
4. **An APPROVED review of exactly the head commit** (`commit_id == head.sha`) **by a listed maintainer who is not the
   PR's author.** Each reviewer's latest decisive review counts: a later "changes requested" or a dismissal revokes
   it. A new push makes every earlier approval stale, so new code is never authorized silently.

Every trust-relevant event (push, label added or removed, review submitted or dismissed) starts a new decision. It
also cancels any run in progress for that PR (`concurrency` with `cancel-in-progress`), and a cancelled run's
evaluation ends incomplete and never passes. The candidate job checks out exactly the commit the decision covered
(the policy's `sha` output), never a newer one. If any check fails, the required check **fails closed** with "not
evaluated: \<reason\>". There's no skip-to-pass option.

**What code can't enforce: the mandatory repository settings.** `pull_request` runs the workflow file from the PR's
head. A same-repository author with write access could edit that file in their PR: skip the policy, read repository
secrets, or add a job that fakes the required check's name. These GitHub-side controls close that, independently of
anything in the PR:

- **Environment `agenttrace` holds the runner key**, never a repository secret. It has required reviewers (the
  maintainers) and "Prevent self-review" on, so every job that would run PR code with the key waits for a
  maintainer's approval **of that run**, and so of that commit. A workflow edited to drop the environment can't read
  the secret at all.
- **A default-branch ruleset: "Require workflows to pass"** with this workflow taken **from the default branch**, or
  CODEOWNERS review on `.github/**`. A PR then can't weaken or replace the evaluation that judges it, and the required
  check is that workflow's `agenttrace` job.
- **`AGENTTRACE_TRUSTED_MAINTAINERS`** is set by admins.

This repository's own demonstration workflow (`.github/workflows/agent-ci.yml`) is **not** such a boundary. It tests
the action, so its policy step comes from the PR's tree. It uses no repository secrets: its runner key is minted for
an AgentTrace that exists only inside the job.

## 3. Workflow architecture (three jobs, three fresh VMs)

| Job | Executes | Holds | Writes |
|---|---|---|---|
| `policy` | no PR code | nothing secret | `trusted`, `reason` outputs |
| `baseline` | the **base** commit (reviewed code), in the agent container | the runner key (0600 file, read once, deleted, masked) | the baseline evaluation, finalized: immutable before the candidate starts (it `needs: baseline`) |
| `candidate` | the **head** commit (trusted under §2), in the agent container | the runner key, same handling | the candidate evaluation |
| `gate` | **no PR code**: only the pinned runner, from the AgentTrace action ref | the runner key | the verdict request; the job summary; sanitized artifacts |

- **The baseline's evidence can't be changed by the candidate.**
  - It is finalized, and database triggers make a closed evaluation immutable (E3).
  - The gate takes the baseline evaluation id from the **baseline** job's output, never from the candidate's.
  - Each job runs on its own fresh runner, so the candidate can't touch the baseline job's files.
- **Least privilege:**
  - `permissions: contents: read` on every job, plus `pull-requests: read` on the policy job only (it reads the
    reviews);
  - `persist-credentials: false` on every checkout;
  - no secret except the runner key, and only in the jobs that need it.
- **Pinning:**
  - Third-party actions are pinned by commit SHA.
  - The runner and SDK are installed from the AgentTrace action's own checkout (the ref the workflow pins), never
    from the PR's tree.
  - The agent image's base is pinned by digest, and its Python dependencies by version.
- **Inputs are untrusted:**
  - Every workflow input reaches scripts only through environment variables, never interpolated into shell.
  - Inputs are validated against strict patterns before use: dataset and gate references, configuration paths
    (relative, inside the workspace, no `..`), registry `module:ATTRIBUTE`, numbers.
- **Budgets:**
  - `max-runs` (cases × repeats × configs, refused before anything runs);
  - `repeats` (at most 10);
  - a per-case deadline;
  - job `timeout-minutes`.
- **Idempotency and cancellation:**
  - Idempotency keys are `gh-<run id>-<attempt>-<side>`. A retried step resumes; a re-run attempt starts fresh.
  - Cancellation finalizes as `cancelled`, so the evaluation is incomplete, there's no PASS, and the check fails.

## 4. Container isolation (`--isolation container`)

Each case's agent process runs in `docker run` with:

| Setting | Effect |
|---|---|
| `--user <host runner uid>:<gid>` (`65534` if the runner is root) | non-root; the host runner can always remove what the agent wrote |
| `--cap-drop ALL`, `--security-opt no-new-privileges` | no capabilities, no privilege gain |
| `--read-only` root filesystem, `--tmpfs /tmp` (small, `noexec,nosuid`) | nothing writable except below |
| one bind mount, read-write: the case's own directory (request, result, a scratch dir) | the only persistent writable storage |
| read-only bind mounts: the trusted runner and SDK, the agent's code paths | code can't be modified |
| `--network none` | no network at all: no internet, no host services, no cloud metadata, no AgentTrace endpoint |
| the relay's Unix socket, bind-mounted | the only way out: telemetry to the supervisor's relay, with the per-case token (E1) |
| `--memory`, `--cpus`, `--pids-limit`, plus the case deadline | resource and time limits |
| `--env-file` (0600, in the case directory) | only the per-case relay variables, `PYTHONPATH` and explicitly passed variables |
| no Docker socket, no host secrets, no home directory, no workspace mounts beyond the above | – |
| `--name at-case-<run id>`, force-removed on completion, failure, timeout and cancellation | cleanup |

**Limitations, stated:**
- **No network means no remote model or API calls** from agent code in this mode. Agents that need them run in the
  process mode (E1 protections only) or in a container whose network the operator explicitly widens. Widening is
  documented as weakening the boundary.
- **Linux hosts only.** The relay's Unix socket is bind-mounted into the container. Docker Desktop on macOS and
  Windows can't share it reliably, so the runner refuses container mode there (GitHub-hosted runners are Linux).
- **The container is not verified by AgentTrace.** The runner records the flags it applied, and the isolation level
  stays `verified: false`.
- **Not a VM:** container escapes, kernel exploits and Docker daemon compromise are out of scope.

## 5. What is tested

- PASS, FAIL and INCONCLUSIVE end to end.
- The fork and untrusted-author policy.
- Missing credentials.
- **Inside the container:** the agent sees no runner key, host environment, home or Docker socket; no network; a
  read-only root and code; it runs as nobody with no capabilities and `NoNewPrivs`; the limits are applied.
- The baseline stays immutable after the candidate.
- Injection attempts through inputs.
- Cancellation, timeouts, crashes, cleanup.
- The `max-runs` budget.
- Summary links to E7 pages.

## 6. Security review findings (fixed before review)

- **The supervisor imported agent code.**
  - Loading the entrypoint registry, the agent's local scorer and its `prepare` hook all ran inside the process
    that holds the AgentTrace key.
  - Fixed: in container mode the registry is described inside a locked-down container
    (`agenttrace_runner.describe`), and the supervisor builds inert stubs. No agent scorer runs on the host (the
    server scores, E4), and `prepare` hooks are refused.
  - Tested with a registry whose import writes a marker on the host: none appears.
- **Socket paths over the AF_UNIX limit** (a deep `TMPDIR`) broke the relay. Fixed: a private 0700 directory under
  `/tmp` when needed.
- **The docker CLI ran with the agent's restricted environment**, which broke the Docker context. It now gets the
  supervisor's own environment, minus anything carrying the key.
- **GitHub runtime and OIDC tokens** (`ACTIONS_*`, `GITHUB_TOKEN`) and secret-shaped variables are removed from the
  runner's environment. Agent containers never see the supervisor's environment anyway.
- **The demo workflow takes its policy step from the PR's own tree** (by design: it tests the action). A job-level
  same-repository condition keeps forks from running any step of it.
- **`ci gate` passed the CA path unvalidated.** It is now a validated workspace-relative path, like every other input.
- **Summaries:** every dynamic value is markdown-escaped (no tables, links, HTML or code fences injectable) and
  key-shaped values are redacted. Artifacts keep only `verdict.json` and `summary.md`.

## 7. Limits

- **Trusted PR code only** (§1). A malicious candidate can shape its own evidence. Fork PRs are never evaluated with
  credentials (they fail closed). Option B (credential-free candidate execution) is deferred.
- **Container mode is Linux-only** (Docker Desktop can't share the relay socket) and **has no network**. Agents that
  call remote models or APIs, like the external ReAct agent with Ollama, run only in process mode (E1 protections),
  which isn't a boundary against hostile code on a `sudo`-capable runner.
- **`prepare` hooks need `operate`** (for example, registering an agent's policies). Runner keys never have it, so an
  operator performs that preparation, and container mode refuses such hooks.
- **The repository's own demonstration workflow runs in one job** with an in-job AgentTrace, since there's no shared
  deployment. Its summary links point at that ephemeral server. The three-job template is for a real deployment.
- **Docker daemon trust:** the runner user needs Docker, and Docker access is root-equivalent on the host. Agent code
  never gets the socket.

## 8. Validation (local, before review)

| Check | Result |
|---|---|
| Backend `pytest -m "not ollama"` on macOS | 881 passed, 19 skipped (15 are the Linux-only container and end-to-end tests), 6 deselected |
| The same container and Agent CI suites on Linux (docker-in-docker sandbox) | `test_runner_e6_container.py` 15/15; `test_agent_ci_e6.py` 44/44; E1/E3/E5 runner suites pass on Linux |
| ruff · mypy (backend 138, runner 19 files) | clean · clean |
| Dedicated TLS smoke on this branch's images | 10/10 |

**Live, over TLS,** on the dedicated stack (nginx TLS edge, OIDC). The action's `ci` steps ran from a Linux container
on the stack's network, with every case in a per-case container, using the 12-case fixture dataset with 3 repeats
per side:

| Run | Result |
|---|---|
| Seeded regression (`REGRESSION = True`) | **FAIL**, exit 3; required check fails. 6 cases with `new_safety_failure` + `stable_regression`; the failing case's trace shows `send_email` blocked |
| Revert (a new workflow run) | **PASS**, exit 0; required check passes |
| Noisy candidate | FAIL in this sample (noise hit every repeat of some cases); never PASS |
| Candidate cancelled after 11 uploads | runner `cancelled`, server `incomplete` (25 of 36 missing); **INCONCLUSIVE**, exit 4; required check fails; no containers left |
| Navigation | summary link → sign-in → verdict page 200 → failing case → trace page 200, with the prohibited call visible |
| Secrets | the runner and operator keys appear in no stack container log and in no CI output, summary or artifact |

**External ReAct agent** (unmodified `langchain-ai/react-agent`, local Ollama `qwen2.5:latest`, process mode because it
needs the network and has a `prepare` hook):
- 8 cases × 2 configurations × 2 repeats = 32 runs, all completed and uploaded.
- Server verdict **FAIL** (`preexisting_safety_failure`): the two cases that inject an HTTP 500 into the search tool fail
  the agent's `search_errors` safety policy in both configurations, and the default gate does not allow pre-existing
  safety failures.
- The operator registered the agent's policies beforehand, since its `prepare` hook needs `operate`.

## 9. Final trust-policy review (PR #23)

| Finding (as first committed in `3bc3c6f`) | Fix |
|---|---|
| The label wasn't bound to a commit: once applied, every later push was trusted | Trust needs an APPROVED review of exactly the head commit (`commit_id`); pushes make approvals stale; the candidate checks out the covered commit |
| A write-access PR author could label their own PR | The approval must come from a listed maintainer who isn't the author (GitHub also forbids self-approval) |
| `workflow_dispatch` was trusted for anyone with write access | Only a listed maintainer's dispatch is trusted |
| Removing the label didn't stop a run in progress | `unlabeled`, `pull_request_review` (submitted, dismissed) and every push start a new decision and cancel the run in progress |
| A same-repository author can edit the workflow itself (inherent to `pull_request`) | Not fixable inside the PR: mandatory settings (environment with required reviewers and prevent-self-review; a required workflow from the default branch or CODEOWNERS) |
| The demo workflow's summary links point at its in-job server | The summary says so whenever the dashboard is a loopback address |

## 10. Requirements before any design-partner use

PR #23 was merged into this private development repository under an explicit, owner-approved exception. Its Agent
CI trust check reported "not evaluated", because a solo-maintainer private repository on the free plan can't satisfy
commit-bound approval or configure the GitHub-side protections. **That exception covers only this repository.**
Agent CI is **not** secure for untrusted contributions, here or anywhere. A partner deployment must meet every item
below before it relies on a verdict:

| # | Requirement | Why | How (GitHub) |
|---|---|---|---|
| 1 | **Protected runner-key environment** | the key must be released only to a run a maintainer approved | environment `agenttrace` holds `AGENTTRACE_RUNNER_KEY` (never a repository secret); required reviewers = maintainers; "Prevent self-review" on |
| 2 | **Required workflow or protected workflow files** | `pull_request` runs the PR's own workflow file; an author could weaken or fake the evaluation | ruleset "Require workflows to pass" with the workflow taken from the default branch, or CODEOWNERS review of `.github/**` with branch protection |
| 3 | **Trusted-maintainer approval of the exact commit** | trust is a decision about one commit, never a branch or a label | `AGENTTRACE_TRUSTED_MAINTAINERS` set by admins; at least one maintainer other than each PR author; the `agenttrace:trusted` label; reviews are commit-bound, so pushes invalidate them |
| 4 | **Appropriate repository permissions** | anyone who can push a branch or edit workflows in the repository can run code in CI | write access only for trusted people; workflow token `contents: read` by default; the AgentTrace runner key source-bound with `ingest` scope only |
| 5 | **Isolation limits for network-dependent agents understood** | container mode has no network; agents that call remote models or APIs must use process mode, which is not a boundary | for such agents, accept that the PR code runs with the runner's privileges on a fresh VM, or wait for Option B |
| 6 | **Option B (credential-free candidate execution) is deferred** | today the candidate job holds the runner key, so trusted-code approval is mandatory | until Option B exists, never evaluate code from people you would not give the runner key |

Also, unchanged:
- container mode is Linux-only, a container rather than a VM, and records `isolation=container` as unverified;
- Docker access is root-equivalent for the runner's user;
- PR code can still fake its own evidence, so the boundary protects credentials and the baseline, not the evidence's
  honesty.
