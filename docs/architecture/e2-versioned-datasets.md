# E2: versioned evaluation datasets

Branch `feat/e2-versioned-datasets` (based on `main` @ `fb32b58`, with E1 merged). This is the first of two stacked
changes; E3 (durable evaluations) builds on it.

## What it adds

- **Datasets** (`agent_datasets`): a name, an owning **agent** and an owning **source**, a description, and who created
  it. A dataset can't be created for a built-in agent, for an agent registered to another source, or for a reserved
  source.
- **Versions** (`agent_dataset_versions`): an immutable, normalized list of cases, with a version number (1, 2, …), a
  content hash, the case count and ids, a size, a note, and who created it.
  - **The content hash is the runner's `cases_hash`:** sha256 of canonical JSON (sorted keys, compact separators) over
    the cases normalized by the runner's `Case` schema, in order. So an evaluation (E3) can prove which cases it ran.
    Tested against the runner's own function.
  - **Never modified:**
    - an identical upload returns the existing version (HTTP 200, `created: false`), whatever the key order,
      whitespace or omitted defaults;
    - any other content, including a different case order, becomes a new version (201);
    - there's no update path, and a **database trigger refuses UPDATE and DELETE** on both tables;
    - numbering is serialized by a row lock, and unique constraints on (dataset, version) and (dataset, content hash)
      make concurrent uploads safe (tested with 8 identical and 8 distinct parallel uploads).
- **Validation (JSONL or a `cases` list):** the runner's case schema exactly, with unknown fields refused. Also:
  - **tool mode `live` is refused at upload** (the runner would refuse to run it anyway);
  - case ids must be unique;
  - at most 5,000 cases, 64 KB per case and 8 MB per version;
  - errors name the line (the first 20 are reported) and nothing is stored.
- **Audit:** `dataset.created` and `dataset.version_created` (version, hash, case count; never the case content). An
  identical re-upload records nothing.

## Who may do what

| Caller | List / read | Create a dataset or version |
|---|---|---|
| A person with `read` (viewer and up), or a service key with `read` | every dataset | – |
| A person with `operate` (operator, admin), or a legacy key with `operate` | every dataset | ✓ |
| A **runner** key (`evaluate`, no `read`) | **only datasets whose source is one of the key's sources, and whose agent is one of its agents if the key is agent-restricted.** Anything else gets the same 404 as a dataset that doesn't exist | – (403) |
| An SDK key | – (403) | – (403) |

Runner reads go through a narrow allow-list in `v3/auth.py` (`EVALUATE_READ_PATHS`): the dataset list, one dataset,
its versions, and one version (with `include_cases`).

## API (`/api/v3/datasets`)

- `POST /`: `{name, agent_id, source, description?}`.
- `GET /` (`?agent_id=`) and `GET /{id}`: the latest version and a version count.
- `POST /{id}/versions`: `{jsonl}` or `{cases}`, plus an optional `note`. Returns 201 for a new version, 200 for an
  identical one.
- `GET /{id}/versions` and `GET /{id}/versions/{n}` (`?include_cases=true` for the content).

## UI

`/datasets` lists datasets with their latest version. Operators create datasets and upload a JSONL file or pasted
text. The page says when an upload created a new version and when it was identical, and shows validation errors by
line. Anyone can browse versions and view their cases. Write buttons use the role-aware `Button` (the API still
authorizes).

## Migration `6b00102ee15f`

**Additive:** two tables, named constraints, the immutability trigger and its function. On a disposable copy of the
dev database, upgrade, downgrade and re-upgrade kept the data hash identical, and `alembic check` was clean.

## Limits

- **Cases live in PostgreSQL** as JSONB (at most 8 MB per version). There's no object storage yet.
- **No deletion or archival** of datasets (immutable by design). Removal is an operator database action.
- **Imports and exports:** no import from production traces, and no export endpoint beyond `include_cases`.
