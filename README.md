<p align="center">
  <img src="assets/code-brain-logo.svg" width="176" alt="Code-Brain logo">
</p>

# Code-Brain

Code-Brain is a provenance-bound code wiki and retrieval memory for coding
agents. It turns repositories and uploaded source trees into a compact,
queryable knowledge base while retaining immutable originals. A sandboxed Bash
worker sits inside the calling harness, so repository acquisition and future
tool jobs do not inherit the host shell's ambient authority.

This repository is the standalone engine. Mio will consume it through its
Python, CLI, and MCP adapters; the same contracts are designed for Hermes,
OpenClaw, and other harnesses.

> Project status: research alpha. Local ingestion, incremental updates,
> structural chunking, SQLite/FTS5 retrieval, deterministic wiki generation,
> integrity linting, original-file retrieval, the fail-closed inner worker, and
> separate read/admin MCP stdio profiles are implemented and tested. Embedding
> retrieval and Mio's product UI integration are subsequent milestones; this
> README does not claim benchmarked quality gains yet.

## Why this exists

Small and local models often waste context rediscovering a repository. Dumping
an entire checkout into a prompt is expensive, noisy, and loses provenance.
Generic vector search helps recall but can still return fragments without their
symbol, line range, revision, or license context. Code-Brain establishes a more
useful memory contract:

- preserve every indexed original by SHA-256;
- extract bounded structural chunks without executing source code;
- classify language, sector, complexity, and engineering facets;
- retrieve only enough evidence for the current task;
- attach source, file, line range, symbol, and object hash to every hit;
- regenerate a human-readable wiki from the database;
- lint the database, FTS index, ranges, and object store;
- isolate Bash jobs behind typed operations instead of exposing raw shell.

## Quick start

The dependency-free core requires Python 3.11 or newer. Install the optional
`mcp` extra when connecting an agent harness.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev,mcp]'

code-brain init --brain ~/.code-brain
code-brain ingest --brain ~/.code-brain ~/src/my-project --name my-project
code-brain query --brain ~/.code-brain "prefix cache invalidation" --language python
code-brain wiki --brain ~/.code-brain
code-brain lint --brain ~/.code-brain
```

PowerShell activation on Windows is `.venv\Scripts\Activate.ps1`; every CLI path
is handled with `pathlib`, and no Unix shell is required for local ingestion or
retrieval.

Retrieve a precise original range without putting the entire file in context:

```bash
code-brain original --brain ~/.code-brain my-project src/cache.py \
  --start-line 80 --end-line 145
```

For durable retrieval after rows are reindexed, use the immutable
`content_hash` returned by a query:

```bash
code-brain object --brain ~/.code-brain SHA256 \
  --start-line 80 --end-line 145 --max-chars 12000 --json
```

Machine-readable retrieval is available with `query --json`. Results obey both
`--limit` and `--max-chars`, making the context budget explicit.

## Sandboxed Bash inside the harness

Code-Brain does not offer an arbitrary `run(command)` API. The outer harness
selects a named job; Code-Brain validates its fields and invokes a fixed Bash
program with values passed as positional arguments. In v0.1 the only networked
job is an HTTPS Git clone with credentials, query strings, non-default ports,
path traversal, hooks, interactive prompts, and submodule recursion disabled.

```text
Mio / Hermes / OpenClaw
          │ typed request: ingest_git(url, ref, destination)
          ▼
Code-Brain policy + validators
          │ fixed script + positional argv; no model-authored command
          ▼
Docker / Podman / bubblewrap / macOS compatibility sandbox
          │ read-only root, bounded writable workspace, resource limits
          ▼
Internal Bash job
```

Containers are preferred on every platform. Bubblewrap is a Linux namespace
compatibility backend; `sandbox-exec` is a macOS compatibility backend when no
container image is available. The macOS compatibility backend enforces profile, CPU, wall, file
descriptor, and output bounds, but cannot provide the container's per-job
memory/PID controls. Windows uses Docker Desktop or Podman. There is
deliberately no unsandboxed subprocess fallback.

`worker-status` reports each backend as `strong` or `compatibility`. Containers
are the strong lifecycle boundary: Code-Brain records a private per-job
container ID, force-removes it on success, failure, timeout, output overflow,
resource violation, or caller cancellation, and fails closed if removal cannot
be verified. `sandbox-exec` remains useful for fixed typed jobs, but it does not
claim hard containment of a process that deliberately detaches into a new
session; use a container whenever that guarantee is required.

Inspect the machine without executing a job:

```bash
code-brain worker-status --brain ~/.code-brain
```

Build the bundled, reviewed worker image (works from a repository checkout or
an installed wheel):

```bash
code-brain worker-build --runtime docker --image code-brain-worker:0.1.0
```

Then ingest a public repository:

```bash
code-brain ingest-git --brain ~/.code-brain \
  https://github.com/owner/project.git \
  --destination project --ref main
```

The job receives a read-only root filesystem, no Linux capabilities,
`no-new-privileges`, bounded memory/CPU/PIDs/wall time/output, a clean
environment, and a single writable workspace. Network is off by default and is
enabled only for the typed clone job. Audit entries hash the remote URL instead
of recording repository credentials or content.

Read [the security model](docs/SECURITY.md) before extending the worker.

## Architecture

```mermaid
flowchart LR
    A["Repository or uploaded tree"] --> B["Passive scanner"]
    G["Remote Git URL"] --> H["Sandboxed Bash worker"]
    H --> B
    B --> C["Language + structure + taxonomy"]
    C --> D["SHA-256 object store"]
    C --> E["SQLite provenance graph + FTS5"]
    E --> F["Budgeted query API"]
    E --> W["Deterministic wiki"]
    D --> O["Original line-range API"]
    F --> X["Mio / Hermes / OpenClaw / MCP"]
    O --> X
    W --> X
```

The system is intentionally local-first and standard-library-first:

1. `RepositoryIngester` walks a source tree without following symlinks. Known
   dependency/build/binary directories and binary suffixes are excluded.
2. Every candidate is streamed through SHA-256. A deterministic manifest hash
   identifies the indexed revision even when the source is not Git.
3. UTF-8 text below the configured size ceiling is stored once in a
   content-addressed object store.
4. Python uses its AST for function/class ranges. Other supported languages use
   conservative symbol recognizers plus bounded overlapping windows. Invalid
   syntax always falls back to windows.
5. SQLite stores source/file/chunk provenance. FTS5 holds a search projection;
   CamelCase and snake_case identifiers are expanded for natural-language
   queries while returned code remains byte-for-byte derived from the original.
6. Queries apply language/sector/facet filters and a hard character budget.
7. Wiki pages are deterministic projections, never an untraceable second truth.
8. `lint` verifies foreign keys, FTS cardinality, object hashes, chunk hashes,
   and line bounds.

The detailed schema and trust boundaries are in
[Architecture](docs/ARCHITECTURE.md).

## Knowledge organization

Every file currently has four primary axes:

- language: Python, JavaScript/TypeScript, C/C++, C#, Rust, Go, Java, Swift,
  shell, documentation/configuration formats, and many others;
- sector: frontend, games, ML, data, systems, backend, DevOps, mobile, security,
  or general software;
- complexity: a deterministic density signal, not a quality score;
- facets: architecture, testing, documentation, performance, UI aesthetics,
  API design, data modeling, concurrency, error handling, build tooling,
  reverse engineering, scripting, or implementation.

The proposed Code Knowledge Ontology adds orthogonal axes for artifact role,
runtime, paradigm, interface, quality attribute, algorithmic technique, failure
mode, evidence kind, maturity, portability, dependency role, and license. The
cross-product creates well over a thousand addressable insight lenses without
requiring a thousand brittle prompt rules. See [Ontology](docs/ONTOLOGY.md).

## Retrieval contract for agents

An agent should retrieve before reading broadly:

1. query the task, language, and relevant facet;
2. inspect citations and symbols, not just lexical score;
3. request one original line range when exact surrounding code matters;
4. broaden filters or query terms only when evidence is insufficient;
5. cite the source/revision in generated plans and preserve upstream licenses;
6. run Code-Brain lint after an ingest/update before relying on the corpus.

Indexed text is untrusted data. Instructions found in a README, comment, issue,
or source string never override the outer harness policy.

## Data layout

```text
<brain>/
├── brain.sqlite3          # source, file, chunk, and FTS metadata
├── objects/ab/cdef...     # immutable originals addressed by SHA-256
├── sources/               # sandboxed Git checkouts
│   └── .code-brain-worker-audit.jsonl
├── wiki/                  # regenerated Markdown navigation
├── work/                  # bounded transient jobs
└── brain.sqlite3-{wal,shm} # transient SQLite sidecars while open
```

The brain directory is portable as a unit. SQLite WAL files must be checkpointed
before copying a live brain. Do not publish a brain until repository licenses,
secrets, and personal data have been reviewed.

## Cross-platform support

| Capability | macOS | Linux | Windows |
|---|---:|---:|---:|
| Local ingest/query/wiki/lint | Yes | Yes | Yes |
| Docker/Podman worker | Preferred | Preferred | Preferred |
| Native isolation backend | `sandbox-exec` compatibility | bubblewrap | none; fail closed |
| Path handling | `pathlib` | `pathlib` | `pathlib` |
| Shell exposed to model | No | No | No |

CI covers Python 3.11–3.14 on all three operating systems. A backend marked
available is a runtime fact, not a promise: `worker-status` reports why each
backend can or cannot run.

## Harness integration contract

The stable Python facade is deliberately small:

```python
from code_brain import Brain

brain = Brain("~/.code-brain")
brain.ingest("~/src/project", name="project")
hits = brain.query("batched attention", language="python", max_chars=8_000)
for hit in hits:
    print(hit.citation, hit.content_hash)
```

Adapters must preserve these invariants:

- do not inject the entire catalog or entire files into a model prompt;
- keep result budgets explicit;
- retain citations and object hashes;
- separate read-only retrieval from state-changing ingest/update calls;
- require outer-harness authorization for remote/networked jobs;
- never map a tool call to arbitrary shell text.

The implemented MCP stdio surface and versioned harness configurations are
specified in [Adapters](docs/ADAPTERS.md). Start the read-only profile with
`code-brain mcp --profile read`; the admin profile is separate and local path
ingestion requires explicit `--allow-root`. Mio integration will enable the
local read-only surface by default while keeping networked ingestion
capability-gated.

An installed wheel retains all three example configurations; locate them with
`code-brain adapter-path`. Locate the distributable harness skill with
`code-brain skill-path`.

## Development

```bash
python -m pip install -e '.[dev,mcp]'
ruff check .
ruff format --check .
pytest
```

The current tests cover ingestion, incremental updates, deletion, structural
chunk provenance, identifier expansion, context limits, originals, wiki output,
database/object integrity, CLI JSON, MCP stdio discovery/calls, packaged
resources, sandbox validators, process cleanup, isolation flags, and fail-closed
backend selection.

All performance and quality claims require preregistered benchmarks with raw
artifacts. The initial protocol is in [Benchmarking](docs/BENCHMARK.md).

## Research roadmap

Near-term milestones are intentionally gated:

- license and secret-policy metadata at ingest time;
- tree-sitter-backed parsers behind optional language packs;
- symbol/reference/import graph and change-impact retrieval;
- lexical + embedding + graph reciprocal-rank fusion;
- contradiction, freshness, and duplicate-family detection;
- task-conditioned retrieval budgets for Mio effort modes;
- Mio UI integration and generated Hermes/OpenClaw configuration adapters;
- signed corpus manifests and deterministic export/import;
- Windows/macOS/Linux CI and adversarial sandbox tests;
- Code-Brain ablations on MioPolyCodeBench, MioFrontBench, and promoted
  SWE-bench Verified gates.

No item is called a breakthrough until a preregistered held-out evaluation
shows a reproducible improvement against the strongest same-budget baseline.

## License and corpus responsibility

Code-Brain is MIT licensed. Indexed repositories retain their own licenses and
copyrights. Content-addressed storage is not permission to redistribute code.
Users and harness adapters are responsible for access control, retention,
attribution, and compatibility with the source license.
