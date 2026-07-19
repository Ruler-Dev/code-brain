# Retrieval quality guide

## Query construction

Use concrete behavior plus one or two constraints: “incremental AST cache
invalidation TypeScript” is better than “cache”. Search synonyms when naming
differs. CamelCase and snake_case symbols are expanded automatically.

Use language, sector, and facet filters only when they are known; a wrong filter
can hide the best evidence. Increase `limit` after changing query terms, not as
the first response to weak results.

When the task targets one repository, always pass its source name. An omitted
scope searches the full brain by design; an empty scope is rejected rather than
falling back to global retrieval. Prefer `evidence` when implementation, tests,
documentation, and task-specific facets should share one hard character budget.

## Evidence sufficiency

One implementation chunk may explain mechanics but rarely establishes a
contract. Look for its interface, call sites, tests, configuration, and
benchmark. For architecture, obtain at least two independent edges. For a bug,
seek both the failing path and the state mutation that enabled it.

## Context economy

Start with 4–8 hits and 8–12k characters. Use chunk IDs and original ranges to
zoom in. Do not repeat identical snippets in the model context. Summaries must
retain citations and distinguish direct observations from inference.

An evidence bundle records the source/language/sector scope that produced it.
A dependency graph additionally records scan bytes and typed omissions. Do not
infer that a dependency is absent from a graph whose `complete` field is false.

## Freshness and conflict

Compare source revision and object hashes. When examples conflict, prefer the
version matching the target dependency/runtime and evidence with tests. Do not
silently merge incompatible patterns.
