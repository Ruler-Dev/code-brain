# Code-Brain workflows

## Repository orientation

1. Run `stats` and confirm the expected source exists.
2. Query the product/component name plus “architecture”, filtered by language
   when known.
3. Query entry points, configuration, tests, and documentation separately.
4. Read exact original ranges only around decisive symbols.
5. Build a source-cited architecture map; mark inferred edges as inference.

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

## Remote ingest

Run `worker-status`; require an available safe backend. Use an HTTPS URL without
credentials, a simple destination, and an explicit ref. If the default branch
is unknown, determine it outside the model-facing raw-shell path or ask the
operator. Run lint after ingest.
