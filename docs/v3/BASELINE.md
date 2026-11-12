# V3 baseline (measured 2026-11-11, before any V3 change)

Checkout: branch `feat/v3-reliability` created from `main` = `origin/main` = `3bb4cdb` (merge of PR #1, V2 Autopilot `402ea98`
on top of V1 `6f17dad`). Working tree clean.

| Check | Command | Result |
|---|---|---|
| Lint | `cd backend && ../.venv/bin/ruff check app tests ../examples ../sdk` | clean |
| Types | `../.venv/bin/mypy` | no issues (90 files) |
| Migrations | `alembic current` / `alembic check` | head `42c21bf25769`, no drift |
| Backend tests | `../.venv/bin/pytest -m "not ollama"` | **150 passed**, 3 deselected (real-Ollama) |
| Frontend types / lint | `npx tsc --noEmit`, `npm run lint` | clean, 0 warnings |
| Frontend unit | `npx vitest run` | **11 passed** |

Persisted data at baseline: 831 traces, 796 executions, 4 Autopilot jobs, 2 configuration versions (v1 active).
Services: PostgreSQL (Docker, healthy), Ollama (no model loaded), API :8000, production UI :3000. Memory 78% free.

Not re-run at baseline (they are heavy and were last verified on 2026-11-11 for V2): Playwright (9 + 2 opt-in),
real-Ollama tests (3), production build. They are re-run in P5.

Known limitations carried from V2 (docs/LIMITATIONS.md): research-only optimizer; SDK agents observable only; no
authentication; query planning outside the search space; the run explorer shows hashes rather than readable config versions.
