# Pilot data: access removal, export and deletion

For the operator. What testers are promised is in [PILOT_TERMS.md](PILOT_TERMS.md), section 4. This page describes
what the current version can actually do. It's limited, so the terms must match it.

## Why there is no "delete this tester" button

- **Append-only by design.** AgentTrace keeps evidence. Evaluations, scores, verdicts, datasets, diagnoses, proposals,
  experiments, validations, releases and the audit log are append-only. Database triggers refuse `DELETE` on 21 tables
  (check with
  `select distinct event_object_table from information_schema.triggers where event_manipulation = 'DELETE'`).
- **Why no per-source deletion procedure:** deleting one source's records would mean switching those triggers off and
  deleting across many related tables in the right order. This version has no reviewed, tested procedure for that, so
  there is none here. Do not improvise one on the live pilot database.

## What you can do today

### A. Remove a tester's access (immediately, always available)

```bash
./scripts/pilot.sh admin disable-user --email <email>      # ends every session now
./scripts/pilot.sh keys list                               # find keys bound to their sources
./scripts/pilot.sh keys revoke --key <id>                  # for each of them
./scripts/pilot.sh admin list                              # check: DISABLED, no pending invitation
```

From then on nothing can be read or sent with their identity or keys. Their records stay in the database, visible
only to administrators.

### B. Export a tester's data (on request, best effort)

The tester can read their own records through the API while their access is active. For example, with a key of
theirs: `GET /api/traces?limit=…`, `GET /api/traces/{id}`, `GET /api/v3/evaluations`, `GET /api/v3/datasets/{id}/versions/{n}?include_cases=true`.
After access is removed, you can produce the same JSON as an administrator and send it to them through a channel you
both trust.

### C. Delete data

| Option | What it deletes | When |
|---|---|---|
| **End-of-pilot deletion** (default promise) | the whole pilot database and backups | when the pilot ends: `docker compose -p agenttrace-pilot -f deploy/dedicated/docker-compose.yml down -v`, then delete the backup files and any off-machine copies (OPERATIONS.md, section 8) |
| **Early full reset** | everything, for every tester | only with every tester's agreement, for example when few testers remain; same commands, then set the pilot up again |

**When a tester asks for deletion before the pilot ends:**
1. Remove their access now (A).
2. Tell them in writing what happens next. Their data stays in the pilot database, accessible only to the operator,
   until the end-of-pilot deletion on `<end date>`, or an earlier full reset if every tester agrees.
3. If that isn't acceptable to them, offer an early full reset to all testers. If that isn't possible, say so plainly.
   Don't promise a deletion this version can't perform.
4. After the deletion, confirm it to them in writing, including the backups.

## Backups

- Backups contain every tester's data. Delete them on the schedule in PILOT_TERMS.md, and delete all of them,
  including off-machine copies, at the end of the pilot.
- A backup restored later would bring deleted data back. Never restore a backup taken before a promised deletion.

## Owner decision

If testers need per-tester deletion during the pilot, it needs its own change: a reviewed, tested deletion command
that removes one source's records in dependency order, writes an audit record and refuses to run on anything but the
pilot project. It is listed as an open item in [LAUNCH_CHECKLIST.md](LAUNCH_CHECKLIST.md).
