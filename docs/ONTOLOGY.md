# Code Knowledge Ontology

## Goal

The ontology describes reusable code knowledge without confusing similarity
with quality. It is multi-axial: a fragment can simultaneously be TypeScript,
frontend, state-management, asynchronous, performance-sensitive, tested,
browser-portable, and backed by benchmark evidence.

Combining the controlled values below yields far more than 1,000 addressable
“insight lenses.” Code-Brain does not pretend that each combination is already
populated. Classifiers must emit evidence, confidence, and ontology version;
unknown is preferable to a fabricated label.

## Core axes

| Axis | Representative controlled values |
|---|---|
| Language | Python, JS, TS, C17, C++20/23, C#, Rust, Go, Java, Swift, shell, SQL, shader, markup |
| Artifact role | library, service, CLI, UI, test, benchmark, migration, build, deployment, example, documentation |
| Sector | frontend, games, ML, data, systems, backend, DevOps, mobile, embedded, scientific, creative tooling |
| Architecture | layered, hexagonal, event-driven, ECS, plugin, pipeline, actor, data-oriented, client/server, local-first |
| Paradigm | procedural, object-oriented, functional, declarative, reactive, concurrent, metaprogramming |
| Interface | function, class, module, CLI, HTTP, RPC, event, file format, database, UI component |
| Technique | cache, batching, vectorization, memoization, streaming, pooling, retry, idempotency, transactions, scheduling |
| Quality | correctness, readability, maintainability, performance, accessibility, aesthetics, reliability, security, portability |
| Failure mode | timeout, race, leak, deadlock, injection, overflow, stale cache, partial write, schema drift, UX ambiguity |
| Evidence | source, unit test, integration test, property test, benchmark, profile, trace, screenshot, documentation, issue |
| Maturity | sketch, example, prototype, production, deprecated, compatibility shim |
| Dependency role | runtime, development, build, peer, optional, platform, generated, vendored |
| Portability | browser, macOS, Linux, Windows, iOS, Android, WASM, container, bare metal |
| Change semantics | additive, breaking, migration, refactor, optimization, fix, rollback, experiment |
| License | SPDX identifier, detected file, inherited/unknown, attribution and redistribution constraints |

## Evidence record

A future classifier record follows this conceptual form:

```json
{
  "axis": "quality",
  "value": "performance",
  "confidence": 0.82,
  "evidence": [
    {"path": "bench/prefill.py", "start_line": 40, "end_line": 71}
  ],
  "classifier": "signals-v2",
  "ontology": "code-brain-1"
}
```

Deterministic direct observations (extension, AST symbol, test filename) are
separate from heuristic inferences (sector, maturity, architectural style).
Model-authored summaries must cite observations and retain the model/config hash.

## Current alpha mapping

The alpha implements language detection, one primary sector, a normalized
branch-density complexity signal, and initial engineering facets. It is a thin
vertical slice of this ontology. It does not yet label quality, maturity,
license compatibility, or architectural correctness.

## Packs and extensions

Ontology packs will be versioned data files, not hard-coded mega-prompts. Packs
may add a language, framework, domain, or evidence extractor. A pack cannot
redefine an existing identifier incompatibly. `code-brain lint` will validate
IDs, parent relationships, aliases, mutually exclusive sets, evidence schemas,
and migration mappings.

Examples include Three.js/WebGPU games, MLX inference kernels, ASP.NET services,
embedded C, reverse-engineering formats, Bash/PowerShell automation, and design
systems. Harness adapters may activate relevant packs per task instead of
injecting every taxonomy term into context.
