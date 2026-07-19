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

## Implemented controlled axes

| Axis | Representative controlled values |
|---|---|
| Artifact role | benchmark, build, CLI, configuration, deployment, documentation, example, library, migration, service, source, test, UI |
| Paradigm | concurrent, declarative, functional, metaprogramming, object-oriented, procedural, reactive |
| Interface | class, CLI, database, event, file-format, function, HTTP, module, RPC, UI-component |
| Technique | async I/O, batching, cache, idempotency, memoization, pooling, retry, scheduling, streaming, transactions, vectorization |
| Quality signal | accessibility, benchmark, determinism, documentation, error handling, resource bounds, test assertions, type safety |
| Failure mode | deadlock, injection, memory leak, overflow, partial write, race, retry exhaustion, schema drift, stale cache, timeout, UX ambiguity |
| Evidence kind | benchmark, configuration, documentation, integration/property/unit test, migration, profile, source, trace |
| Maturity | compatibility shim, deprecated, example, production signal, prototype, sketch |
| Portability | Android, browser, container, iOS, Linux, macOS, POSIX, WASM, Windows |
| Dependency role | build, development, generated, optional, peer, platform, runtime, vendored |
| License signal | copyright notice, license file/text, SPDX declaration |

Language, sector, complexity, and retrieval facet remain first-class file
metadata rather than insight axes. This avoids duplicating exact structural
metadata as heuristic observations. `code-brain vocabulary` (or the MCP
`codebrain_insight_vocabulary` tool) is the authoritative machine-readable
vocabulary.

## Evidence record

Each persisted observation follows this implemented form:

```json
{
  "axis": "quality-signal",
  "value": "resource-bounds-evidence",
  "confidence": 0.92,
  "evidence": [
    {
      "origin": "content",
      "signal": "content:resource-bound",
      "start_line": 40,
      "end_line": 40
    }
  ],
  "extractor": "deterministic-signals",
  "version": "code-brain-ontology/1"
}
```

The surrounding `InsightRecord` additionally carries insight/file IDs, source
URI and revision, relative path, and language. Evidence origins are `path`,
`metadata`, or `content`; only content evidence may carry line ranges. Multiple
signals for the same file/axis/value are bounded and deduplicated.

## Extraction and integrity semantics

Extraction scans at most 250,000 characters/20,000 lines per file, emits at
most 128 insights, and retains at most four evidence pointers per insight.
Rules are deterministic and optionally language-gated. When no stronger
artifact-role evidence exists, `source` is emitted at lower confidence; unknown
values are otherwise preferable to invention.

The store enforces confidence bounds, controlled axis/value pairs, unique
file/axis/value/extractor/version records, foreign keys, and atomic activation
with files/chunks/FTS. `lint` independently revalidates vocabulary, JSON shape,
origin/range semantics, line bounds, and current index/ontology versions.

These are observations, not quality verdicts. For example,
`benchmark-evidence` proves that benchmark-shaped evidence was detected; it
does not prove the benchmark is sound or the implementation is fast.

## Packs and extensions

Future ontology packs should be versioned data files, not hard-coded mega-prompts. Packs
may add a language, framework, domain, or evidence extractor. A pack cannot
redefine an existing identifier incompatibly. `code-brain lint` will validate
IDs, parent relationships, aliases, mutually exclusive sets, evidence schemas,
and migration mappings.

Examples include Three.js/WebGPU games, MLX inference kernels, ASP.NET services,
embedded C, reverse-engineering formats, Bash/PowerShell automation, and design
systems. Harness adapters may activate relevant packs per task instead of
injecting every taxonomy term into context.
