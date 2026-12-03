# Pilot onboarding and offboarding

How a developer joins and leaves the AgentTrace invite-only pilot. The operator's commands are in
[OPERATIONS.md](OPERATIONS.md); terms testers accept are in [PILOT_TERMS.md](PILOT_TERMS.md).

The pilot is for about 5 to 10 invited developers. It runs on one machine that the operator controls, and it is
online only while the operator has it running. It is not a production service.

## 1. For the operator: inviting a tester

1. **Agree on the basics first, by email.** Send the tester [PILOT_TERMS.md](PILOT_TERMS.md) and ask them to reply
   that they accept it. Keep the reply. Ask which email address they sign in with (it must be a verified address at
   the identity provider, for example a Google account).
2. **Choose the tester's source name.** One source per tester, unique, lower-case, for example `pilot-alex`. Every
   trace, dataset and evaluation the tester creates belongs to it, and the tester sees only their own sources.
3. **Invite them:**

   ```bash
   ./scripts/pilot.sh admin invite --email alex@example.com --role operator --sources pilot-alex --days 7
   ```

   - `operator` lets the tester send traces, build datasets, suites and gates, and score evaluations.
   - Use `viewer` for someone who only reads.
   - Do not give testers `approver` or `admin`. Release reviews are done by a second person, never by the person who
     proposed the change.
4. **Send the sign-in link** (`<pilot URL>/signin`) and the [walkthrough](#3-for-the-tester-first-session)
   below. No email is sent by AgentTrace itself.
5. **Check it worked:** `./scripts/pilot.sh admin list` shows the member with `sources=pilot-alex` after their first
   sign-in.

The invitation expires after `--days` (default 7). If it expires, invite again; nothing else changes.

## 2. For the operator: changing or removing access

| Situation | Command |
|---|---|
| Give a tester a second source (for example CI) | `./scripts/pilot.sh admin set-sources --email alex@example.com --sources pilot-alex,pilot-alex-ci` |
| Pause a tester (ends their sessions now) | `./scripts/pilot.sh admin disable-user --email alex@example.com` |
| Resume a paused tester | `./scripts/pilot.sh admin enable-user --email alex@example.com` |
| Withdraw an invitation not yet used | `./scripts/pilot.sh admin list` (shows the invitation id), then `./scripts/pilot.sh admin revoke-invitation --id <id>` |
| Revoke a key (leak, lost laptop) | `./scripts/pilot.sh keys list`, then `./scripts/pilot.sh keys revoke --key <id>` |
| Review what happened | `./scripts/pilot.sh admin audit` |

**Offboarding a tester** at the end of their participation:
1. Disable the user and revoke their keys and any pending invitation.
2. Ask whether they want their data deleted. If so, follow [DATA_DELETION.md](DATA_DELETION.md) and confirm in writing.
3. Note the date in your pilot log.

## 3. For the tester: first session

**Before you start**
- You need the email address the operator invited, and an account at the sign-in provider for it.
- Use synthetic or non-sensitive data only. See [PILOT_TERMS.md](PILOT_TERMS.md).
- The pilot may be offline when the operator's machine is off. Your agent keeps working; the SDK drops telemetry it
  cannot deliver after a bounded number of retries and reports it, and it never raises into your agent.

**Steps**
1. **Sign in** at the link you were sent. Your home page lists *your sources*: everything you send and create belongs
   to them.
2. **Create a key:** Settings → *Your API keys* → type `sdk`, tick your source, choose an expiry (at most 90 days).
   Copy the secret when it is shown: it is never shown again. Creating a key needs a recent sign-in; if you are asked
   to sign in again, do so and retry.
3. **Connect your agent:** Settings → *Get started* walks through installing the SDK and sending a first trace. The
   short version (Python):

   ```python
   import os

   from agenttrace_sdk.v3 import V3Client, start_span, trace_run

   client = V3Client(endpoint="https://<public host>", agent_id="my-agent", source="pilot-alex",
                     api_key=os.environ["AGENTTRACE_API_KEY"])
   with trace_run(client, "first run"):
       with start_span("step"):
           ...
   print(client.flush())   # a DeliveryReport: what was accepted or rejected
   ```

   LangGraph agents can use `LangGraphV3Handler` instead (Settings → *Integrations*).
4. **Inspect the trace:** *Traces* shows each run, its spans, tool calls and any policy findings. A completed run is
   not proof that every step succeeded: check tool-call status and findings.
5. **Evaluate:** create a dataset (*Datasets*), a scoring suite and a gate, then run an evaluation with a `runner`
   key. *Evaluations* shows scores and the gate verdict, with every number traced to recorded runs.
6. **Improvements and release readiness:** you can read the improvement and release records for your sources. In
   this pilot the operator creates proposals, experiments and release proposals with you; model-backed features
   (AI diagnosis and generated proposals) are off unless the operator says otherwise, and they are never simulated.

**Rotating or revoking your key:** Settings → *Your API keys*. Rotation issues a new secret and keeps the old one
working for a grace period you choose (0 to 168 hours). Revoke immediately if a key may have leaked, and tell the
operator.

## 4. Feedback and bugs

The default channel is **email to the operator** (`<operator contact email>` in [PILOT_TERMS.md](PILOT_TERMS.md)).

- **Bugs:** include the time and time zone, what you did, what you expected, the error shown, and any trace or
  evaluation id. Never include key secrets (`atk_…`), cookies or sensitive data.
- **Feedback:** what you tried, what worked, and what was confusing or missing. Short is fine.
- **Security problems:** email only, subject line starting with `SECURITY`.
- **Access, export or deletion requests:** email.

**GitHub issues (optional, owner decision).** The repository is public, so anyone with a GitHub account can open an
issue with the *Pilot bug report* and *Pilot feedback* templates in `.github/ISSUE_TEMPLATE/`. Issues are public:
never put trace contents, keys, email addresses or security problems in them.

**Triage (operator):** acknowledge within `<response days>` working days, label `pilot` plus `bug` or `feedback`, and reply when a
fix is deployed (with the image tag). Problems that affect isolation or keys come first.
