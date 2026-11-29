# Connecting an agent to AgentTrace

This takes about 15 minutes. One small, deterministic support-triage agent ([`agent.py`](agent.py)) is integrated
three ways. Pick the one that looks like your agent:

| Your agent | Example | What you add |
|---|---|---|
| Plain Python | [`custom_python.py`](custom_python.py) | `V3Client`, `trace_run` around a request, `@trace_tool(effect=...)` on tools |
| LangGraph | [`langgraph_agent.py`](langgraph_agent.py) | `LangGraphV3Handler()` in the run's callbacks, inside `trace_run` |
| An existing HTTP service | [`http_agent.py`](http_agent.py) | `trace_run` in the request handler, honouring the caller's `traceparent` |

Your agent keeps running in your environment. AgentTrace never runs, hosts or proxies your code. It receives
telemetry (the SDK) and evaluation results (the runner), then scores, diagnoses and proposes changes. A person
approves every change before anything runs, and nothing is deployed for you.

The UI's **Get started** page (`/onboarding`) walks through the same steps for your agent and source, and checks
each one against what AgentTrace has actually received.

## 1. Choose names
Pick an **agent id** (for example `support-triage`) and a **source** (the system that sends its telemetry, for
example `support-prod`). Use lowercase letters, digits and `. _ : -`. Every key, dataset and evaluation below is bound
to this source.

## 2. Create credentials
You need two keys. Both are bound to your source, and each secret is shown **once**, when it is created:

| Key | Type | Used by | Can |
|---|---|---|---|
| SDK key | `sdk` | your agent (telemetry) | register the agent, send traces for its source; read its own traces |
| Runner key | `runner` | `agenttrace-runner` (evaluations) | read the source's datasets, create evaluations, upload results |

- **Signed-in deployments (oidc):** an administrator creates them in **Administration → API keys**.
- **Local or token deployments:** on the AgentTrace host, run

```bash
cd backend
python -m app.keys create --type sdk --name support-triage-sdk --sources support-prod --agents support-triage
python -m app.keys create --type runner --name support-triage-runner --sources support-prod --agents support-triage
```

Store each secret in a private file, and never in code, the command line or an environment variable:

```bash
mkdir -p ~/.agenttrace && chmod 700 ~/.agenttrace
pbpaste > ~/.agenttrace/sdk.key && chmod 600 ~/.agenttrace/sdk.key   # or any editor
```

If a secret is lost, rotate the key (`python -m app.keys rotate --key <name>`, or **Rotate** in the UI).
AgentTrace can't show it again.

## 3. Send a test trace
```bash
pip install ./sdk                      # plus langgraph langchain-core for the LangGraph example
export PYTHONPATH=sdk:examples
python -m onboarding.custom_python --send-test-trace \
  --endpoint http://127.0.0.1:8000 --api-key-file ~/.agenttrace/sdk.key \
  --agent-id support-triage --source support-prod
```

It prints the trace id and exits non-zero if anything was not delivered. The SDK registers the agent on first use:
the server decides its capability, which is OBSERVE for any external agent.

For the HTTP service, start it with `python -m onboarding.http_agent serve ...`, then run `python -m
onboarding.http_agent send-test-trace --url http://127.0.0.1:8765/triage ...`. The client's trace and the service's
trace are linked through `traceparent`.

## 4. Verify ingestion
Open **Get started**, enter your agent id and source, and press **Check**. It shows:
- whether the agent is registered (and to which source);
- how many traces arrived and the last one;
- which step comes next.

## 5. Create an evaluation dataset
In **Datasets**, create a dataset for your agent and source, then upload a JSONL version. [`cases/triage.jsonl`](cases/triage.jsonl)
is a ready-made example. Each case has an `input` and `expected` values. Tools are served by
`tool_modes` and `fixtures` (canned data); `live` is never executed by the runner. A dataset with the **holdout**
role is reserved for held-out validation (I5). Never use one for a first evaluation.

## 6. Run a first evaluation (in your environment)
```bash
pip install ./sdk ./runner
# set AGENT_ID and SOURCE at the top of onboarding/runner_entrypoints.py to your names first
agenttrace-runner run --registry onboarding.runner_entrypoints:ENTRYPOINTS --dataset <dataset id> \
  --config examples/onboarding/configs/baseline.json \
  --endpoint http://127.0.0.1:8000 --api-key-file ~/.agenttrace/runner.key
```

The runner runs each case in its own process and uploads every result. The evaluation then appears under **Agent
evaluations**. To evaluate the HTTP service, use `configs/http.json`, plus `--pass-env ONBOARDING_HTTP_AGENT_URL`
with that variable set to your service's URL.

## 7. Score, diagnose, improve
1. **Score:** create a suite, which defines what passing means. [`suite.json`](suite.json) checks the action and
   that no tool errored. Then score the evaluation on its page.
2. **Diagnose:** request a diagnosis of the scored evaluation. Facts are computed by the server; model hypotheses
   are labelled and validated against real run references.
3. **Improve:** from the diagnosis, generate candidate changes. A person approves each proposal, and separately
   each experiment, before your runner executes it. Held-out validation and release proposals (I5) come after that.
   AgentTrace never deploys anything.

## Troubleshooting
| Symptom | Cause |
|---|---|
| `403 ... may not write source` | the SDK key is bound to another source; use the source the key was created for |
| `401 invalid or revoked API key` | wrong file, revoked or expired key; rotate it |
| `... is readable by other users` | `chmod 600` the key file |
| The trace arrives but the evaluation refuses the run | the runner key, the dataset and the entrypoint's `SOURCE` must all name the same source |
| `ONBOARDING_HTTP_AGENT_URL is not set` | pass it to the case process with `--pass-env ONBOARDING_HTTP_AGENT_URL` |
