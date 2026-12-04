# First tester: the operator's runbook

The shortest safe path from the merged `main` to one invited tester, in order. Each step links to the detailed page.
Nothing here has been done for you. Spending stays $0: no paid plan, card or add-on at any step.

## 0. Before anything is public

- [ ] **Public access decided** ([ARCHITECTURE.md](ARCHITECTURE.md), section 7, decision 1):
  - Tailscale Funnel only with Tailscale's written confirmation that the pilot fits the Personal plan;
  - otherwise (**recommended default**) no shared server: the tester runs AgentTrace on their own machine
    (tester-hosted, section 9). No $0 tunnel has been verified for both browser and SDK traffic: zrok's free
    interstitial is served to non-browser clients too.
- [ ] **Terms values filled** in a file outside the repository (`PILOT_TERMS.md` placeholders: operator name, contact
  address, end date, retention, backup location, identity provider, tunnel provider).

## 1. Accounts you need (all free)

| Account | What for | Notes |
|---|---|---|
| Google account you already have | OIDC client in Google Cloud | no billing account; no project billing |
| Tailscale (only with its written confirmation) | public HTTPS to the pilot | decision 1; not needed for a tester-hosted first test |
| GitHub (this repository) | landing page on GitHub Pages | [SITE.md](SITE.md), "Publishing to GitHub Pages" |

## 2. Configure

1. **Google OIDC client** ([OPERATIONS.md](OPERATIONS.md), section 2): type "Web application"; redirect URI
   `https://<public host>/api/auth/callback`; enable "session age claims"; keep the client secret in your password
   manager only.
2. **Build pinned images** from the reviewed commit ([OPERATIONS.md](OPERATIONS.md), section 1):
   `agenttrace-backend:pilot-<commit>` and `agenttrace-web:pilot-<commit>`.
3. **Pilot home** (`~/.agenttrace-pilot`, outside the repository):
   ```bash
   ./scripts/pilot.sh init
   $EDITOR ~/.agenttrace-pilot/pilot.env        # image tags, public host and URL, issuer, client id
   printf '%s' '<client secret>' > ~/.agenttrace-pilot/secrets/oidc_client_secret
   chmod 644 ~/.agenttrace-pilot/secrets/oidc_client_secret
   ./scripts/pilot.sh origin-cert
   ```
   In `pilot.env`, set `AGENTTRACE_OIDC_REQUEST_AUTH_TIME=true` after enabling session age claims. Keep
   `AGENTTRACE_MODEL_FEATURES=false` unless a local model is configured.
4. **Start locally and check** (nothing is public yet):
   ```bash
   ./scripts/pilot.sh preflight && ./scripts/pilot.sh up && ./scripts/pilot.sh status
   ./scripts/pilot.sh backup && ./scripts/pilot.sh restore-verify ~/.agenttrace-pilot/backups/<newest>.dump
   ```
5. **Turn on public access** (only now), then do a dry run with an address of your own before inviting anyone:
   - Funnel: `tailscale funnel --bg --https=443 https+insecure://localhost:28443`, then `tailscale funnel status`.
   - Check from outside your network: sign-in completes, an SDK trace is ingested and the runner records an
     evaluation. If any of these fails, turn public access off and use the tester-hosted path (section 9).
   - zrok is not recommended: its free interstitial is served to every User-Agent by default, so SDK and runner
     requests would likely get an HTML page; removing it needs a card. See ARCHITECTURE.md, decision 1.

## 3. Invite the first tester

```bash
./scripts/pilot.sh admin bootstrap --org "AgentTrace pilot" --workspace pilot      # once
./scripts/pilot.sh admin invite --email you@example.com --role admin                # you
./scripts/pilot.sh admin invite --email <tester> --role operator --sources pilot-<name>
./scripts/pilot.sh admin list
```

- One source per tester, never shared.
- Send them the sign-in link (`<public URL>/signin`), the landing page, [QUICKSTART.md](QUICKSTART.md) and the
  terms. Only the invited Google address can sign in; any other account is refused with `no_access`.

## 4. How the tester connects their agent

Their part is [QUICKSTART.md](QUICKSTART.md):
1. sign in, open **Settings → Your API keys**, create an `sdk` key for their source (it needs a recent sign-in);
2. install the SDK and run the section 3 example with their agent id and source;
3. see the trace under **Traces**; then evaluate with a `runner` key ([runner/README.md](../../runner/README.md)).

Their agent must declare their own source: a key bound to `pilot-<name>` is refused for any other source.

## 5. Verify they see only their own data

Before and after their first session:
- As an administrator, `GET /api/traces` shows their traces under their source only.
- Ask them to confirm the Traces and Evaluations pages list only their runs.
- If you have a second test account, sign in with it (a different source) and check that their trace, evaluation
  and verdict ids return "not found" and lists are empty. `scripts/pilot_smoke.sh` runs the same matrix against
  the real stack.

## 6. Feedback

- Email to the pilot contact address, or GitHub issues using the pilot templates. Issues are **public**: no trace
  contents, keys or email addresses there.
- Security problems: private vulnerability reporting ([SECURITY.md](../../SECURITY.md)) or email with `SECURITY`
  in the subject.

## 7. Revoke access

```bash
./scripts/pilot.sh admin disable-user --email <tester>      # ends every session immediately
./scripts/pilot.sh keys list                                # their keys (bound to their source)
./scripts/pilot.sh keys revoke --key <id>                   # each of them
./scripts/pilot.sh admin list                               # DISABLED, no pending invitation
```

Their records stay until the end-of-pilot deletion ([DATA_DELETION.md](DATA_DELETION.md)).

## 8. Stop the pilot safely

1. Turn public access off first (`tailscale funnel --https=443 off`).
2. `./scripts/pilot.sh backup`, then copy it off the machine ([OPERATIONS.md](OPERATIONS.md), section 5).
3. `./scripts/pilot.sh stop`: containers stop, every volume is kept; `up` resumes.
4. Ending the pilot for good, and deleting its data, is a separate step ([OPERATIONS.md](OPERATIONS.md), section 8).

## 9. Tester-hosted first test (no public access)

The default while no $0 tunnel is confirmed. Nothing of yours is exposed and no tester data reaches your machine.

1. The tester clones the repository at the reviewed commit and runs it locally: `./scripts/bootstrap.sh`, then
   `./scripts/run_backend.sh` and `./scripts/run_frontend.sh` (local auth mode, loopback only; README, section 15
   "Quick Start"). Model features can stay off; nothing needs a model.
2. They follow [QUICKSTART.md](QUICKSTART.md) section 3 with `endpoint="http://127.0.0.1:8000"` and no `api_key`
   (local mode accepts loopback requests without a key), using their own agent id and source.
3. Feedback comes by email or a pilot issue template (no trace contents in public issues). Their data never leaves
   their machine; deleting it is theirs to do (stop the stack and remove its Docker volumes).

What this doesn't test: your Google sign-in, invitations and tester isolation on a shared server. Those were
rehearsed locally with a fake identity provider ([LAUNCH_CHECKLIST.md](LAUNCH_CHECKLIST.md)) and stay untested
with real users until public access is decided.
