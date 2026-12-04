# Pilot launch checklist

Every box is the owner's to tick. Nothing here has been done for you: no accounts, tunnels, DNS records or hosted
pages were created. Until every **Gate** item is ticked, keep Funnel off: the pilot stays unreachable from the
internet even while the stack runs.

The ordered path to the first invited tester, with commands, is [FIRST_TESTER.md](FIRST_TESTER.md).

## Gate 1: decisions (ARCHITECTURE.md, section 7)

- [ ] Tunnel chosen. Tailscale Funnel only with Tailscale's written confirmation that an unpaid invite-only pilot is
      within the Personal plan (ARCHITECTURE.md, section 7, decision 1); otherwise the tester-hosted fallback, or wait.
- [ ] Mac pilot machine: the open-source `tailscale` + `tailscaled` build is installed, and `tailscale funnel status`
      works on it (the App Store and Standalone apps aren't listed for Funnel).
- [ ] Identity provider chosen and its OAuth client created, with no billing account and no payment method.
- [ ] Off-machine backup location chosen (for example an encrypted external disk).
- [ ] Landing page and docs host chosen. GitHub Pages from this public repository (no new account), Cloudflare Pages
      (free, direct upload), or not hosted at all.
- [ ] How testers send bugs and feedback: GitHub issues (templates in `.github/ISSUE_TEMPLATE/`) and/or email.
- [ ] Model features: off (default) or on with a local model. If on, PILOT_TERMS.md, section 3 must say so.

## Gate 2: configuration and security

- [ ] Images built from a reviewed commit and pinned in `pilot.env` (OPERATIONS.md, section 1).
- [ ] `./scripts/pilot.sh preflight` passes with no warnings. In particular, no test overlay is in use.
- [ ] Redirect URI set at the provider: `https://<public host>/api/auth/callback`.
- [ ] Google only: "session age claims" enabled and `AGENTTRACE_OIDC_REQUEST_AUTH_TIME=true`. Then sign in, open
      Administration and confirm a key can be created there without the "sign in again" loop. If it still loops,
      administer through the CLI only.
- [ ] Your own admin account signs in. A second account, invited as a test tester with its own source, sees none of
      your traces. Delete nothing; just disable that test account afterwards.
- [ ] `./scripts/pilot.sh status` shows only the edge published on `127.0.0.1:28443`.
- [ ] With Funnel on: the public URL shows the sign-in page over HTTPS, and `/api/ready` answers. Then turn Funnel
      off again until launch.

## Gate 3: data protection

- [ ] First backup taken and `restore-verify` passed. Copy it off the machine.
- [ ] A daily backup job is scheduled (cron or launchd running `./scripts/pilot.sh backup`).
- [ ] PILOT_TERMS.md completed: every `<placeholder>` filled, every statement true for how you run the pilot.
- [ ] Deletion promise matches DATA_DELETION.md (end-of-pilot deletion, access removal on request).
- [ ] Contact address for access, deletion and security requests is monitored.

## Gate 4: tester readiness

- [ ] Each tester has received PILOT_TERMS.md and confirmed acceptance in writing.
- [ ] Each tester is invited with their own source (ONBOARDING.md, section 1), with role `operator` or `viewer`.
- [ ] The walkthrough (ONBOARDING.md, section 3) was tried once end to end with a test account.

## Launch

- [ ] `tailscale funnel --bg --https=443 https+insecure://localhost:28443`
- [ ] Send sign-in links.
- [ ] First day: check `./scripts/pilot.sh admin audit` and `./scripts/pilot.sh logs api` for refusals and errors.

## Known open items (not blockers, but tell testers)

- No per-tester deletion during the pilot (DATA_DELETION.md).
- Scoped testers can't create proposals, experiments, validations or release proposals themselves in this version.
  The operator does it with them (ARCHITECTURE.md, section 5).
- Availability depends on the operator's machine. There is no monitoring beyond health checks.
- Edge rate limits are shared by all testers behind the tunnel.
