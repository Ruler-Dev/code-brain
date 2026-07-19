# Benchmark and research protocol

## Questions

Code-Brain is useful only if it improves coding outcomes or reduces cost. The
evaluation separates:

1. retrieval recall/precision and provenance accuracy;
2. task success and code quality;
3. prompt tokens, time to first useful edit, and total wall time;
4. ingestion/update latency and storage overhead;
5. regressions caused by stale, irrelevant, or copied code.

## Arms

For the same model, quantization, harness, effort budget, task set, and machine:

- baseline with ordinary repository tools;
- Code-Brain lexical retrieval;
- Code-Brain hybrid retrieval when implemented;
- Quality gate without Code-Brain;
- Quality gate plus Code-Brain;
- Markov/effort routing plus Code-Brain;
- Ponytail plus the best promoted retrieval policy.

The experiment must not grant Code-Brain extra hidden wall time or tokens. Cache
state, trial order, tool schemas, repository revision, and sandbox backend are
recorded. A retrieval/index built from held-out solutions is forbidden.

## Suites

- MioPolyCodeBench: multi-file Python, JavaScript/TypeScript, C17, C++20/23,
  C#/.NET, build, test, refactor, performance, and tool-call tasks.
- MioFrontBench: functional UI, responsiveness, accessibility, performance,
  visual regression, and blinded human aesthetic judgments.
- Repository-memory tasks: architecture location, analogical implementation,
  dependency migration, bug localization, and cross-repository transfer.
- SWE-bench Verified only after smaller promotion gates pass.

## Metrics and integrity

Primary quality metrics are preregistered task tests and blinded rubrics.
Secondary metrics include compile/lint/typecheck rates, regression count,
retrieval citation precision, accepted edit ratio, output tokens, model time,
retrieval time, prefill/decode throughput, and peak memory.

Every result artifact binds source commit, dirty-state digest, environment lock,
model/drafter identifiers and hashes, corpus manifest, benchmark manifest,
random seed, arm allocation, start record, terminal record, and evaluator hash.
Confidence intervals and paired deltas are reported. Smoke tests authorize only
pipeline claims; they cannot establish a quality or speed breakthrough.

## Promotion

A candidate advances only when it improves the preregistered primary metric,
does not exceed its token/wall budget, retains tool-call correctness, and has no
material language or platform regression. “Breakthrough” is reserved for a
large, reproducible, held-out gain against the strongest same-budget baseline.
