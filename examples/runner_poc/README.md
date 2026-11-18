# Runner proof of concept (M1-P): superseded

The proof of concept (commit `64d4453`) validated the runner architecture. Its results and findings are recorded in
`docs/architecture/runner-poc-results.md`.

Its reusable parts now live in the installable **`agenttrace-runner`** package (`runner/agenttrace_runner/`):
one subprocess per case, enforced deadlines, repeats, provenance and isolation labels. The example agents, cases
and configurations moved to `examples/runner_examples/`. See `runner/README.md` and
`docs/architecture/m2-runner-foundation.md`.
