# Code-Brain workflows

## Repository orientation

1. Run `stats` and confirm the expected source exists.
2. Run `overview SOURCE` for ontology roles, entrypoints, hubs, and graph
   completeness.
3. Run `graph --source SOURCE` only within an explicit work budget.
4. Request a source-scoped `evidence` bundle for the concrete task.
5. Read exact original ranges only around decisive symbols.
6. Mark unresolved or omitted edges as uncertainty, never as absence.

## Analogical implementation

1. Query for the behavior and engineering facet, not a target filename alone.
2. Retrieve at least one implementation and its tests/call sites.
3. Extract constraints, failure behavior, concurrency rules, and dependencies.
4. Implement in the target repository's conventions.
5. Run target tests; never execute the indexed source during ingestion.

## Frontend aesthetics

Query design tokens, layout, responsive breakpoints, accessibility, motion, and
visual tests as separate evidence families. A screenshot or polished component
without keyboard/focus/contrast evidence is incomplete. Do not copy branding or
licensed assets without permission.

## Performance technique

Retrieve benchmark setup, parity checks, workload distribution, warm/cold cache
state, hardware/runtime versions, and the optimized implementation. Treat a
number without those bindings as anecdotal. Rebenchmark in the target runtime.

## Local update

Run `update`, `lint`, and `wiki` in that order. An update reindexes changed and
deleted files but does not contact Git remotes.

## Single-file snapshot

Use `ingest-file` with a stable source name and a portable relative path. The
input must be one regular UTF-8 file. Use `--overwrite` only when intentionally
replacing the complete prior snapshot for that source name. Never copy a file
manually into `sources/.uploads`; let Code-Brain stage, validate, activate, and
roll back the snapshot. A later `update` reads the brain-managed copy rather
than the original external path, which keeps the source portable.

## Remote ingest

Run `worker-status`; require an available safe backend. Use an HTTPS URL without
credentials, a simple destination, and an explicit ref. If the default branch
is unknown, determine it outside the model-facing raw-shell path or ask the
operator. Run lint after ingest.
