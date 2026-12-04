# Developer quickstart (pilot)

From an invitation to a first trace and a first evaluation. Every API route named here is checked against the code
when the docs site is built (`scripts/build_site.py --check`).

`<pilot URL>` is the address the operator sent you, and `pilot-you` stands for the source assigned to you (your home
page lists it).

## 1. Sign in and create a key

1. Open `<pilot URL>/signin` and sign in with the email address that was invited.
2. Go to **Settings → Your API keys** and create an `sdk` key for your source.
   - Copy the secret (`atk_…`) when it's shown. It's never shown again.
   - Store it in your password manager or a file only you can read:

     ```bash
     install -m 600 /dev/stdin ~/.agenttrace/sdk.key <<< "atk_…"
     ```

## 2. Install the SDK

The SDK isn't on PyPI. Install it from the repository archive the operator gives you:

```bash
pip install ./sdk                     # depends only on httpx
pip install langchain-core            # only for LangGraph agents
```

## 3. Send a first trace (any Python agent)

```python
import os
from pathlib import Path

from agenttrace_sdk.v3 import V3Client, start_span, trace_run, trace_tool

client = V3Client(endpoint=os.environ["AGENTTRACE_URL"], agent_id="my-agent", source="pilot-you",
                  api_key=Path("~/.agenttrace/sdk.key").expanduser().read_text().strip())


@trace_tool("lookup_order", effect="read")   # declare what the tool may change: read / write / irreversible
def lookup_order(order_id: str) -> dict:
    ...


with trace_run(client, "answer a ticket"):
    with start_span("plan"):
        ...
    lookup_order("A-1001")

report = client.flush()   # DeliveryReport: what was accepted, rejected or dropped; never raises into your agent
print(report)
```

- **Where:** the trace appears under **Traces** within seconds.
- **Agents page:** traces don't register the agent by themselves. To see it under **Agents**, call
  `client.register(display_name="My agent", framework="python")` once with the same key.
- **Run status isn't proof of success:** a run marked completed still needs a check of each tool call's status and
  of any policy findings on the trace page.

**LangGraph agents** don't need code changes inside the graph. Inside `trace_run`, create a handler and pass it as a
callback:

```python
from agenttrace_sdk.langgraph_v3 import LangGraphV3Handler

with trace_run(client, "answer a ticket"):
    handler = LangGraphV3Handler(tool_effects={"lookup_order": "read"})
    graph.invoke(inputs, config={"callbacks": [handler]})
```

See **Settings → Integrations** in the app, or the [integration guide](../v3/INTEGRATION_GUIDE.md).

## 4. Evaluate

1. **Dataset.** **Datasets** → create one for your agent and source, then add a version with your cases (synthetic
   only). Versions are immutable.
2. **Suite and gate.** A scoring suite says how each run is scored; a gate says what "good enough" means. Both are
   versioned, and both are created from the evaluation pages.
3. **Run with the runner.**
   1. Create a `runner` key for your source under **Settings → Your API keys**.
   2. Run your agent on the cases:

      ```bash
      pip install ./sdk ./runner
      python -m agenttrace_runner run --registry my_agents:ENTRYPOINTS --cases cases.jsonl \
        --config baseline.json --config candidate.json --repeats 3 \
        --endpoint "$AGENTTRACE_URL" --api-key-file ~/.agenttrace/runner.key
      ```

   The runner is development-grade isolation, not a sandbox ([runner README](../../runner/README.md)).
4. **Score and compare.** **Evaluations** shows scores per configuration and case, and the gate verdict. Every
   number comes from recorded runs; cases that couldn't be scored are shown as such, never as passes.

## 5. Improvements and release readiness

- **What you can read:** the improvement records (diagnoses, proposals, experiments) and release readiness (held-out
  validations, release proposals, released configurations) for your sources.
- **What the operator does with you in this pilot:** creating proposals, experiments, validations and release
  proposals. A release is approved by someone other than its author.
- **Model-backed features** (AI diagnosis, generated proposals, loops) are refused when no model is configured. They
  aren't simulated.

## What your account can reach

You see only records of your own sources; another tester's records answer like records that don't exist. The full
list of API routes available to your account is in the [API reference](API_PILOT.md), generated from the server's
allowlist.
