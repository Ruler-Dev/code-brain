# Architecture

## Invariants

Code-Brain is built around nine invariants:

1. Originals are immutable and content-addressed.
2. Every retrieved fragment resolves to a source, path, line range, and hash.
3. Ingestion parses bytes but never imports, builds, tests, or executes them.
4. Wiki pages and search projections are rebuildable; the provenance database
   and object store are authoritative.
5. Retrieval has a caller-specified context budget.
6. Shell authority is narrower than harness authority and fails closed.
7. Repository scope is explicit; an empty scope cannot fall back to a global
   search.
8. Ontology and dependency output distinguishes evidence from inference and
   records extractor/policy versions.
9. Resource ceilings are applied before expensive reads; incomplete graph work
   is represented as typed omissions rather than silent absence.

## Components

`Brain` is the stable facade. It owns a `BrainStore`, delegates passive scans to
`RepositoryIngester`, manages portable uploads, queries through the store,
constructs evidence bundles/graphs/overviews, exposes ontology records, and
regenerates the wiki.

`BrainStore` initializes SQLite in WAL mode with foreign keys enabled. The
schema has sources, files, chunks, and insights. FTS5 is a projection containing expanded
identifier tokens. Systems without FTS5 use a bounded `LIKE` fallback; callers
can inspect the active mode through `stats()`.

`RepositoryIngester` performs two passes. The first creates a content manifest
without retaining every file body in memory. The second reads only changed
UTF-8 files, stores their originals, classifies them, and chunks them. One
`BEGIN IMMEDIATE` transaction activates the source revision, changed rows,
deletions, and FTS projection together; a failure preserves the previously
active corpus. Shared immutable objects may remain for future garbage
collection. Requested per-file limits are bounded by an absolute 64 MiB ceiling;
search chunks are at most 32,000 characters with bounded overlap, including for
generated single-line files.

`WikiBuilder` groups file provenance by source, language, sector, and facet. It
writes pages atomically and adds controlled ontology summaries. Wiki pages
contain metadata and navigation rather than large copied code bodies.

`ontology` emits deterministic observations over a controlled vocabulary.
Each record binds axis/value/confidence/extractor/version to path, metadata, or
bounded line evidence. The ingest transaction activates files, chunks,
insights, and FTS rows together.

`graph` extracts passive import/include/module signals across supported language
families. `architecture_snapshot()` binds source revisions, file hashes, chunk
counts, and artifact roles in one SQLite read transaction, preventing mixed
old/new overviews during concurrent re-ingest. Per-file byte/token ceilings,
global scan bytes, file count, and edge count bound the work. Omitted files are
returned with hash, byte count, and reason.

`retrieval` creates source-scoped evidence bundles. It combines lexical
relevance with task-conditioned facet families in deterministic round-robin
order, deduplicates by immutable chunk identity, and applies one final character
budget. The serialized bundle retains its source/language/sector scope.

`web` is a standard-library loopback control surface. Fixed static assets,
Host/Origin/CSRF checks, CSP, bounded request parsers, and path-free public
metadata keep it separate from a deployable network service. It calls the same
`Brain` and typed Git-ingest contracts as CLI/MCP.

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

`insights` records one controlled axis/value observation per file/extractor/
ontology version, confidence, and JSON-encoded bounded evidence. Foreign keys
cascade on file replacement/deletion; lint checks vocabulary, evidence ranges,
confidence, and version coherence.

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
source/language/sector/facet filters. Stable source/path/hash/row tie-breakers
make equal-score order deterministic. `Brain.query` then applies a character
ceiling to the actual snippets.
If the best hit alone exceeds the ceiling it is truncated; otherwise no later
hit is allowed to cross the ceiling. This makes prompt-cost behavior testable.

`Brain.evidence_bundle` performs several filtered queries, rotates across
relevance and requested evidence families, deduplicates immutable chunks, and
preserves the same final budget. Future embedding or graph rankers must preserve
that gate, expose component scores/policy versions, and remain rebuildable.

Immutable original lookup streams UTF-8 in fixed-size blocks, normalizes the
requested line range, and retains only the bounded returned prefix. It still
scans to EOF to report exact original line/full-range counts, but memory does
not scale with object size. Python API output has a 10M-character absolute
ceiling; MCP applies a narrower 100k ceiling.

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
