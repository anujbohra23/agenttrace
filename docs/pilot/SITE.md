# Pilot landing page and developer docs (static site)

`scripts/build_site.py` builds one static folder, `site/dist/`, containing:
- the landing page (`site/landing/index.html` and `styles.css`);
- the developer docs, rendered from the repository's markdown (the list is `PAGES` in the script).

There's no JavaScript, no web fonts, no analytics and nothing loaded from a CDN. Every page carries a strict
Content-Security-Policy.

## What the build guarantees

- **Docs match the code.** Every `/api/…` route named in a published doc exists in the API, and
  `docs/pilot/API_PILOT.md` equals what the server's member allowlist generates. `--check` verifies both, and CI runs
  it.
- **Nothing unfinished is published.** A publish build refuses any unfilled placeholder in the published docs, a
  missing contact address or app URL, a non-HTTPS app URL, and a landing page without screenshots.
- **No executable content from markdown.** Raw HTML in markdown is disabled. Relative links to unpublished files are
  rendered as plain text, and external links get `rel="noopener noreferrer"`.

## Build

```bash
PYTHONPATH=backend .venv/bin/python scripts/build_site.py --check      # consistency only (CI)
PYTHONPATH=backend .venv/bin/python scripts/build_site.py --preview    # local look; marked "preview", noindex
PYTHONPATH=backend .venv/bin/python scripts/build_site.py \
  --contact-email <your contact address> --app-url https://<machine>.<tailnet>.ts.net \
  --values ~/.agenttrace-pilot/site-values.json                       # publish build
```

- **Values file:** `site-values.json` lives in the pilot home, never in the repository, because it holds personal
  details. It's a JSON object mapping each placeholder name to its value:
  `operator name`, `end date`, `notice`, `retention days`, `response days`, `terms date`, `backup retention`,
  `identity provider`, `tunnel provider`, `off-machine backup location`.
  - `pilot URL`, `public host` and `operator contact email` come from the command line.
  - Unknown names are refused.
- **Viewing it:** open `site/dist/index.html` in a browser, or serve it locally with
  `python -m http.server -d site/dist 8099 --bind 127.0.0.1`.
- **After changing the member allowlist** (`backend/app/auth/scope.py`), run `--write-api` and commit
  `docs/pilot/API_PILOT.md`.

## Screenshots

The landing page shows only **real** screenshots of the pilot build, taken from an isolated stack holding synthetic
data. That stack uses its own database, never the development or P2 benchmark data.

- **Where:** PNG files in `site/landing/screenshots/`, named `NN-<topic>.png`. The topics `traces`, `trace`,
  `evaluation`, `verdict` and `release` get captions.
- **How they're made:** the browser spec `frontend/tests/e2e/member-scope-ui.spec.ts` captures them, signed in as a
  pilot tester limited to one source.
  - **Stack:** the disposable OIDC test stack, whose evaluation is synthetic (`scripts/e2e_seed_evaluation.py`).
  - **Database:** the stack needs an **empty, disposable database**. Use a throwaway PostgreSQL container, never the
    development or benchmark database:

```bash
docker run -d --rm --name agenttrace-site-db -e POSTGRES_PASSWORD=site -e POSTGRES_USER=agenttrace \
  -e POSTGRES_DB=site -p 127.0.0.1:55432:5432 postgres:16-alpine
(cd frontend && npm run build)
E2E_DATABASE_URL=postgresql+psycopg://agenttrace:site@127.0.0.1:55432/site PYTHON=.venv/bin/python \
  E2E_SCREENSHOTS_DIR=$PWD/site/landing/screenshots ./scripts/e2e_oidc.sh
docker stop agenttrace-site-db      # removes the container and its data (--rm)
```

## Hosting (owner's decision; nothing has been created)

| Option | Cost and conditions | Notes |
|---|---|---|
| GitHub Pages from **this** repository (recommended since it became public on 2026-12-03) | free for public repositories; uses the owner's existing GitHub account | publish the locally built `site/dist` from a separate `gh-pages` branch that holds only the built files (steps below). No workflow and no repository variables: the values file stays on your machine. The contact address in the build becomes public, as it would on any host |
| **Cloudflare Pages, direct upload** | free plan; no card needed for Pages; a `*.pages.dev` subdomain | upload `site/dist` with `npx wrangler pages deploy site/dist --project-name <name>` after `wrangler login`, or drag and drop it in the dashboard |
| Not hosted | none | send testers the docs folder as an archive |

- **Your steps (none taken yet):** enabling GitHub Pages, or creating the Cloudflare account and Pages project.
- **Before the first upload:** check the provider's current plan terms for limits and charges. On Cloudflare, don't
  add a payment method or enable paid add-ons.
- **The site is public, the app is not.** The site holds no secrets, and the app's sign-in page is the only way in.
  Every app route stays behind sign-in and invitations.

## Publishing to GitHub Pages (owner's steps)

Free for this public repository; no new account. Nothing here has been done.

1. **Build** from the reviewed `main` commit, with your values file outside the repository:
   ```bash
   git switch --detach origin/main
   PYTHONPATH=backend .venv/bin/python scripts/build_site.py --values ~/agenttrace-site-values.json \
     --contact-email <pilot contact address> --app-url <pilot URL>
   ```
   The build refuses unfilled placeholders, a non-HTTPS app URL and a landing page without screenshots.
2. **Check** `site/dist` before it leaves your machine: open `site/dist/index.html`, follow every link, and confirm the
   contact address and pilot URL are the ones you mean to publish.
3. **Publish only the built files** on a `gh-pages` branch that shares no history with `main`. Each update is a
   normal commit on that branch (no force-push):
   ```bash
   tmp="$(mktemp -d)"
   if git ls-remote --exit-code origin gh-pages >/dev/null; then
     git clone -q --branch gh-pages --single-branch "$(git remote get-url origin)" "$tmp"   # update
   else
     git -C "$tmp" init -q -b gh-pages && git -C "$tmp" remote add origin "$(git remote get-url origin)"   # first time
   fi
   find "$tmp" -mindepth 1 -maxdepth 1 ! -name .git -exec rm -rf {} +   # only inside the temporary copy
   cp -R site/dist/. "$tmp" && touch "$tmp/.nojekyll"
   git -C "$tmp" add -A && git -C "$tmp" commit -qm "site: built from $(git rev-parse --short HEAD)"
   git -C "$tmp" push -q origin gh-pages
   ```
   No workflow runs: the CI workflows trigger only on `main` and pull requests, and `.nojekyll` makes Pages serve the
   files as they are.
4. **Enable Pages:** repository **Settings → Pages → Build and deployment → Deploy from a branch**, branch `gh-pages`,
   folder `/ (root)`. The site appears at `https://anujbohra23.github.io/agenttrace/`. Tick **Enforce HTTPS**.
5. **Verify** the published page loads its stylesheet and screenshots (all links are relative, so the `/agenttrace/`
   path works) and that the access-request link opens your mail client.
6. **To take it down:** Settings → Pages → Unpublish site, or delete the `gh-pages` branch.
