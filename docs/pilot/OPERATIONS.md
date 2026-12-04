# Operating the AgentTrace pilot

For the pilot operator (the owner). The architecture and its trade-offs are in [ARCHITECTURE.md](ARCHITECTURE.md);
launch gates are in [LAUNCH_CHECKLIST.md](LAUNCH_CHECKLIST.md). Every command runs from the repository root on the
pilot machine.

Nothing here deletes pilot data:
- `./scripts/pilot.sh stop` keeps all volumes.
- `./scripts/pilot.sh compose` refuses `-v`, `--volumes` and `rm`.
- `restore` takes a safety backup first.

## 1. Build pinned images (once per pilot version)

```bash
git switch --detach <reviewed commit>
docker build -f backend/Dockerfile --build-arg GIT_COMMIT=$(git rev-parse --short HEAD) \
  -t agenttrace-backend:pilot-$(git rev-parse --short HEAD) .
docker build --build-arg GIT_COMMIT=$(git rev-parse --short HEAD) -t agenttrace-web:pilot-$(git rev-parse --short HEAD) frontend
```

Build one image at a time: builds are heavy on a 16 GB machine. Keep the previous tags; they're your rollback.

## 2. First-time setup

```bash
./scripts/pilot.sh init          # ~/.agenttrace-pilot (0700): secrets/ (database password + URL), backups/, pilot.env
$EDITOR ~/.agenttrace-pilot/pilot.env      # image tags, public host and URL, OIDC issuer and client id
printf '%s' '<client secret>' > ~/.agenttrace-pilot/secrets/oidc_client_secret   # from your password manager; then:
chmod 644 ~/.agenttrace-pilot/secrets/oidc_client_secret
./scripts/pilot.sh origin-cert   # self-signed certificate for the edge (the tunnel presents the public one)
./scripts/pilot.sh preflight     # lists every problem; `up` runs it too
```

**Identity provider (Google example):**
1. Create an OAuth client of type "Web application" in a Google Cloud project. No billing account is needed.
2. Set the redirect URI to `https://<public host>/api/auth/callback`.
3. Enable "session age claims" in the Google Auth Platform's advanced settings.
4. Set `AGENTTRACE_OIDC_REQUEST_AUTH_TIME=true` in `pilot.env` (P4-C).

**Tunnel (Tailscale Funnel; you create the account and approve Funnel; see ARCHITECTURE.md, decision 1):**

```bash
tailscale funnel --bg --https=443 https+insecure://localhost:28443   # public https://<machine>.<tailnet>.ts.net
tailscale funnel status
tailscale funnel --https=443 off                                     # take the pilot off the internet
```

- **Why `https+insecure`:** the edge's self-signed origin certificate is accepted on the loopback hop only. Testers
  see Tailscale's publicly trusted certificate.
- **Off by default:** keep Funnel **off** whenever the pilot isn't in use. With Funnel off, nothing is reachable from
  outside, even while the stack runs.

## 3. Start, stop, status

```bash
./scripts/pilot.sh up            # preflight, start, wait until api/worker/web/edge are healthy
./scripts/pilot.sh status        # containers + /api/ready through the edge
./scripts/pilot.sh logs api      # last 200 lines (logs rotate at 10 MB x 5 per container)
./scripts/pilot.sh stop          # clean shutdown; volumes and data kept
```

**Sleep and reboot:**
- **Sleep:** containers pause and resume with the machine. Funnel resumes automatically, and in-flight jobs whose
  leases expired are recovered as interrupted.
- **After a reboot:** start Docker Desktop, then run `./scripts/pilot.sh up`.

## 4. Administrators and pilot users

```bash
./scripts/pilot.sh admin bootstrap --org "AgentTrace pilot" --workspace pilot   # once
./scripts/pilot.sh admin invite --email you@example.com --role admin            # you
```

Invite pilot developers with an assigned source (P4-C). A source name is unique to one tester, for example
`pilot-<name>`:

```bash
./scripts/pilot.sh admin invite --email dev@example.com --role operator --sources pilot-dev
./scripts/pilot.sh admin list                       # members (roles, sources) and invitations (pending, accepted, ...)
./scripts/pilot.sh admin set-sources --email dev@example.com --sources pilot-dev,pilot-dev-ci
./scripts/pilot.sh admin audit                      # the append-only administrative audit log
```

- **Revoke access:**
  - disable the user (`admin disable-user --email <email>`), which ends their sessions immediately;
  - revoke their pending invitation (`admin revoke-invitation --id <id>`);
  - revoke their API keys (`./scripts/pilot.sh keys list`, then `./scripts/pilot.sh keys revoke --key <id>`).
- **Prefer the CLI for admin actions.** The Administration UI does the same things, but needs a recent sign-in that
  the provider must confirm (`auth_time`). If your provider doesn't send it, the UI refuses; use the CLI.
- Run `./scripts/pilot.sh admin --help` and `./scripts/pilot.sh keys --help` for the exact subcommands of the version
  you deployed.

Onboarding and offboarding steps for each tester: [ONBOARDING.md](ONBOARDING.md).

## 5. Backups

```bash
./scripts/pilot.sh backup                       # prints the path; files are 0600 in ~/.agenttrace-pilot/backups
./scripts/pilot.sh restore-verify <file.dump>   # restores into a throwaway project, compares exact row counts
```

- **What a backup holds:**
  - `<name>.dump`, a `pg_dump` custom-format snapshot of one consistent point in time;
  - `.sha256`;
  - `.counts`, exact row counts for every table;
  - `.json`, with the time, Alembic revision and backend image.
- **Schedule:** daily while the pilot is active, and always before an upgrade. A cron or launchd job runs
  `./scripts/pilot.sh backup`.
- **Off-machine copies are your step:** copy the backup files *and* the secrets directory to storage you control,
  such as an encrypted external disk (decision 4).
  - Without the secrets directory a backup still restores, but you'll need new keys and a new OIDC secret.
  - The dump contains pilot users' traces, so treat it as confidential.
- **Verify:** run `restore-verify` on the newest backup weekly. An unverified backup doesn't count.

**Off-machine copy at $0** (tested locally on a pilot backup: encrypt, decrypt, byte-identical, `restore-verify`):

```bash
cd ~/.agenttrace-pilot
N=$(ls -t backups/*.dump | head -1 | xargs basename)
# the passphrase lives in your password manager; `pass:` on the command line would leak it into shell history
tar -cf - backups/$N backups/$N.sha256 backups/$N.counts backups/$N.json secrets \
  | openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -salt -pass file:<passphrase file> -out ~/agenttrace-$N.tar.enc
shasum -a 256 ~/agenttrace-$N.tar.enc > ~/agenttrace-$N.tar.enc.sha256
```

- **Where it goes:** an external disk you own, or storage you already have (for example the free space in an
  existing cloud account). Only the encrypted file and its checksum leave the machine; the passphrase never travels
  with them.
- **Restore test:** `openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -pass file:<passphrase file> -in <file>.tar.enc |
  tar -C <empty directory> -xf -`, then `./scripts/pilot.sh restore-verify <empty directory>/backups/<name>.dump`.
- **Deletion:** off-machine copies follow the same retention and end-of-pilot deletion as local ones
  ([DATA_DELETION.md](DATA_DELETION.md)).

## 6. Upgrades and rollback

1. `./scripts/pilot.sh backup`, then `restore-verify` it.
2. Build the new image tags (section 1) and set them in `pilot.env`.
3. `./scripts/pilot.sh up`. `migrate` applies the additive migrations before the new API and worker start.

**If the upgrade fails:**
- **When it happens:** `migrate` fails, or a service never becomes healthy.
- **To recover:**
  1. put the previous tags back in `pilot.env`;
  2. run `./scripts/pilot.sh up` (the drill in `scripts/pilot_smoke.sh` does exactly this);
  3. if a migration had already been applied and the old version can't run on it, restore the backup from step 1:
     `./scripts/pilot.sh restore <file> --confirm-replace`.

## 7. Recovery runbook

| Symptom | Action |
|---|---|
| Testers get no response | Is the machine awake? Is Docker running? Run `./scripts/pilot.sh status` and `tailscale funnel status`. |
| `status` shows a service unhealthy | `./scripts/pilot.sh logs <service>`, then `./scripts/pilot.sh restart <service>` |
| Worker crashed | Docker restarts it (restart policy). Jobs whose lease expired become FAILED ("lease expired: worker stopped while the job was running"). Re-request them; nothing is retried silently. |
| Sign-in fails for everyone | Check the identity provider status, the client secret file and the system clock. In the API logs, look for `sign-in refused` and its error code. |
| One tester can't sign in | Check `admin list`: the invitation may have expired (invite again), the email may be unverified or different, or the user may be disabled. |
| Disk nearly full | Prune old backups only after copying them off the machine. `docker system df`. Never `docker volume prune`. |
| Database corrupted or lost | `./scripts/pilot.sh restore <newest verified backup> --confirm-replace`, then tell testers which period was lost. |
| Suspected key leak | Revoke the key at once (`keys revoke --key <id>`), check the audit log, and ask the tester to create a new one. |
| Suspected account compromise | Disable the user (this ends their sessions), revoke their keys, turn Funnel off, and review the audit log. |

## 8. Ending the pilot or deleting a tester's data

- **Remove access:**
  - disable the user, revoke their keys and invitations;
  - turn Funnel off when the pilot ends.
- **Deleting a tester's data:**
  - **No per-source deletion in this version.** Records are append-only by design: database triggers refuse deletes on
    the evidence tables. There's no tested procedure to remove one source's records.
  - **When a tester asks:** remove their access immediately, then follow [DATA_DELETION.md](DATA_DELETION.md):
    end-of-pilot deletion by default, or an early full reset with every tester's agreement. Confirm to the tester in
    writing.
- **End of pilot:**
  1. take a final backup only if testers agreed to retention;
  2. stop the stack;
  3. remove the pilot volumes **deliberately**, with
     `docker compose -p agenttrace-pilot -f deploy/dedicated/docker-compose.yml down -v`. This is the only command
     that deletes pilot data, and it's never run by the scripts;
  4. delete the backups as promised in [PILOT_TERMS.md](PILOT_TERMS.md).
