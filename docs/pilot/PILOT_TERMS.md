# AgentTrace pilot: terms, privacy and acceptable use

[//]: # (template-start: this note is removed from the published page by scripts/build_site.py)

**Status: a template for the operator to review and complete before inviting anyone.** It is written in plain
language and is **not legal advice**. It makes no compliance or certification claims.

- **Placeholders:** values in angle brackets (for example `<operator name>`) are filled in at publish time from a
  values file kept outside the repository (docs/pilot/SITE.md). The build refuses to publish while any is missing.
- **Before publishing, check every statement is true for how you run the pilot.** In particular, section 3 says no
  analytics (add them if your static host injects any) and that models run locally (change it if not). If a
  statement doesn't match, change the statement or change how you run the pilot.

[//]: # (template-end)

## 1. What the pilot is

- An **invite-only evaluation** of AgentTrace, a tool that records, evaluates and helps improve AI agents. It is
  offered free of charge to about 5 to 10 invited developers, for feedback.
- It runs on **one machine operated by `<operator name>`**, reached through an HTTPS tunnel. It is **not a production
  service**: there is no uptime commitment, no support hours and no service level of any kind.
- It may be **offline at any time**, for example when the machine is asleep, restarting or being upgraded. Planned
  downtime is announced by email when possible; unplanned downtime may not be.
- Features may change or be removed during the pilot. The pilot ends on `<end date>` or earlier with `<notice>`
  notice by email.

## 2. What you agree to (acceptable use)

- **Send synthetic or non-sensitive data only.** Do not send personal data about other people, credentials, secrets,
  payment data, health data, or anything confidential to your employer or customers. AgentTrace redacts some
  secret-shaped values (API keys, bearer tokens, passwords, database URLs) by pattern, but it is not a data-loss-
  prevention system and cannot be relied on to catch everything.
- Use only the sources assigned to you and the keys issued to you. Keep key secrets private; revoke a key at once if
  it may have leaked, and tell the operator.
- Do not attempt to access other testers' data, bypass access controls, overload the service, or probe it for
  vulnerabilities beyond what the operator has agreed with you in writing. If you find a security problem, report it
  privately to the operator.
- Do not use the pilot for anything unlawful, or to run agents that take real-world actions on the pilot's behalf.
- Feedback you give may be used to improve AgentTrace. You are never obliged to give any.

The operator may suspend or end your access at any time, for example if these terms are not followed.

## 3. What is collected and why

| Data | Why | Where it lives |
|---|---|---|
| Your email address, name and provider subject id (from sign-in) | to recognise you and apply your invitation | the pilot database |
| Sign-in and session records (times, expiry; never your password) | security and session management | the pilot database |
| Everything your agents and runners send: traces, spans, tool calls, events, evaluation results | the product itself | the pilot database |
| Datasets, suites, gates, scores, verdicts and other records you create | the product itself | the pilot database |
| An administrative audit log (who invited whom, key creation and revocation, access changes, refusals) | security and accountability | the pilot database |
| Container logs (requests, errors; secrets are not logged) | operating the service | the operator's machine, rotated (5 × 10 MB per service) |
| Backups of the database | recovery | the operator's machine and `<off-machine backup location>` |

- **No analytics, advertising or tracking** scripts are used in the application, the landing page or these docs.
- **Sign-in provider:** signing in uses `<identity provider>`, under its own terms and privacy policy.
- **Tunnel:** traffic reaches the operator's machine through `<tunnel provider>`, which
  terminates HTTPS on the operator's device; the tunnel provider handles connection metadata under its own terms.
- **Models:** model-backed features are off unless the operator tells you otherwise. If enabled, they run on a local
  model on the operator's machine and your data is not sent to a third-party model provider.
- **Who can see your data:** you, and the operator (an administrator sees every source). Other testers cannot. Data is
  not sold or shared with anyone else.

## 4. Retention and deletion

- Your data is kept for the duration of the pilot and deleted within **`<retention days>` days after the pilot ends**, including
  backups, unless you agree in writing to longer retention.
- You can ask at any time for your **access to be removed** (done immediately) and for your **data to be exported**
  (as JSON, best effort).
- **Deletion:** records in AgentTrace are append-only by design (to preserve evidence), and this version cannot delete
  one tester's records on their own. If you ask for deletion before the pilot ends, your access is removed at once and
  your data is kept, readable only by the operator, until the pilot database and its backups are deleted at the end of
  the pilot (or earlier, if every tester agrees to an early reset). The operator confirms deletion in writing. Details:
  [DATA_DELETION.md](DATA_DELETION.md).
- Backups are kept for `<backup retention>` and deleted with the pilot database.

## 5. No warranty

The pilot is provided **as is**, without any warranty, and without any commitment about availability, accuracy or
fitness for a purpose. Evaluation results, diagnoses and recommendations are aids for your judgement, not decisions.
Model-generated output is labelled as such and may be wrong. Do not rely on the pilot for anything important.

## 6. Contact

- Access, export and deletion requests, questions about these terms: **`<operator contact email>`**.
- Security reports: **`<operator contact email>`**, subject line starting with `SECURITY`.
- The operator aims to answer within `<response days>` working days. This is a goal, not a commitment.

_Version `<terms date>`. Changes are sent to testers by email before they apply._
