# Architecture

## Invariants

Code-Brain is built around six invariants:

1. Originals are immutable and content-addressed.
2. Every retrieved fragment resolves to a source, path, line range, and hash.
3. Ingestion parses bytes but never imports, builds, tests, or executes them.
4. Wiki pages and search projections are rebuildable; the provenance database
   and object store are authoritative.
5. Retrieval has a caller-specified context budget.
6. Shell authority is narrower than harness authority and fails closed.

## Components

`Brain` is the stable facade. It owns a `BrainStore`, delegates passive scans to
`RepositoryIngester`, queries through the store, and regenerates the wiki.

`BrainStore` initializes SQLite in WAL mode with foreign keys enabled. The
schema has sources, files, and chunks. FTS5 is a projection containing expanded
identifier tokens. Systems without FTS5 use a bounded `LIKE` fallback; callers
can inspect the active mode through `stats()`.

`RepositoryIngester` performs two passes. The first creates a content manifest
without retaining every file body in memory. The second reads only changed
UTF-8 files, stores their originals, classifies them, and chunks them. One
`BEGIN IMMEDIATE` transaction activates the source revision, changed rows,
deletions, and FTS projection together; a failure preserves the previously
active corpus. Shared immutable objects may remain for future garbage
collection.

`WikiBuilder` groups file provenance by source, language, sector, and facet. It
writes pages atomically. Wiki pages contain metadata and navigation rather than
large copied code bodies.

`SandboxedBashWorker` is an inner harness. Its public methods construct typed
jobs. Backends translate those jobs to a fixed Bash script plus positional
arguments. Container, namespace, and profile layers supply OS isolation;
wall/output guards remain enforced by the Python supervisor.

## Database schema

`sources` records logical identity (`uri`), display name, kind, current local
root, and deterministic revision.

`files` records a source-relative POSIX path, original SHA-256, language,
sector, complexity, facets, byte count, line count, and index time. The unique
key is `(source_id, relative_path)`.

`chunks` records file ownership, stable ordinal for that version, optional
symbol, chunk kind, inclusive line bounds, chunk SHA-256, and source-derived
text. FTS rows point back to chunk IDs.

The store persists a schema version, applies explicit additive alpha migrations,
and fails closed when it encounters a newer schema. Files also persist an index
format version so chunker/taxonomy/search changes force deterministic reindexing.

## Update semantics

A local source's revision is the SHA-256 of sorted `(relative path, content
SHA-256)` pairs. Timestamps do not define identity. Unchanged files retain their
rows; changed files atomically replace chunks and FTS rows; deleted paths cascade.

Git sources are acquired into the brain's `sources` directory by the worker,
then treated as passive local trees. A later milestone adds typed fetch and
detached revision checkout; v0.1 does not silently contact a remote during
`update`.

## Retrieval and context economy

The database returns lexical candidates using FTS5 BM25 and optional exact
filters. `Brain.query` then applies a character ceiling to the actual snippets.
If the best hit alone exceeds the ceiling it is truncated; otherwise no later
hit is allowed to cross the ceiling. This makes prompt-cost behavior testable.

Future hybrid retrieval must preserve this final budget gate and cite all
component scores. Embeddings will be optional, versioned, and rebuildable.

## Failure behavior

- Invalid or binary files are skipped and counted.
- A file changing between manifest and object write aborts and rolls back the
  whole source activation.
- Database mutations roll back on exceptions.
- An invalid object ID is rejected before filesystem access.
- Missing safe sandbox backends raise `SandboxUnavailable`.
- Timeout, output overflow, nonzero exit, or a missing checkout raises
  `SandboxJobFailed` and writes a content-free audit event.
- The Python supervisor kills the native process group on every exit path; for
  Docker/Podman it additionally removes the exact container recorded by a host
  `cidfile`.
