# Security policy

## Reporting a vulnerability

Please report security problems **privately**, through GitHub's private vulnerability reporting:
**Security → Report a vulnerability** on this repository
(`https://github.com/anujbohra23/agenttrace/security/advisories/new`).

- Don't open a public issue, discussion or pull request for a security problem.
- Include what you found, how to reproduce it, the commit or version, and the impact you expect.
- Pilot testers may also use the operator's contact address from their invitation, with a subject line starting
  with `SECURITY`.

This is a one-person project. Expect an acknowledgement within 7 days. Fixes are made on `main`; there are no
maintained release branches.

## Scope

In scope:
- the API (`backend/`), its authentication, authorization and tester isolation (`backend/app/auth/`);
- the web UI and its API proxy (`frontend/`);
- the SDK (`sdk/`) and the evaluation runner (`runner/`);
- the deployment files and scripts (`deploy/`, `scripts/pilot.sh`, `scripts/dedicated_*.sh`);
- the GitHub workflows and the Agent CI action (`.github/`).

Out of scope:
- the vendored upstream agent in `examples/external_react_agent/upstream` (report to its upstream project);
- findings that need a non-default, insecure configuration that the preflight refuses (`scripts/pilot.sh preflight`);
- denial of service by volume against a machine you don't operate;
- the synthetic benchmark and example data.

## What to know before testing

- AgentTrace is pre-release software and not production-hardened. [docs/LIMITATIONS.md](docs/LIMITATIONS.md) lists
  the known limitations, including pattern-based redaction.
- The repository's held-out benchmark files are public and synthetic. They are not secret, so they can't provide new
  held-out evidence; results recorded on them earlier stay valid as records ([docs/LIMITATIONS.md](docs/LIMITATIONS.md),
  "Evaluation").
- Test only against an instance you run yourself. Never test against someone else's pilot without their permission.
- All credentials in this repository are test fixtures or documented local-development defaults (for example the
  local PostgreSQL password in `.env.example`). They protect nothing outside a developer's own machine.

## Repository protections

- GitHub secret scanning and push protection are enabled.
- Workflows use read-only tokens, no repository secrets, and actions pinned by commit SHA. The Agent CI fixture never
  runs for pull requests from forks.
