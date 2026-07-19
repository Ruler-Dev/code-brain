# Harness and MCP adapters

Code-Brain has one canonical harness boundary: a local MCP server over stdio.
Mio, Hermes Agent, OpenClaw, and generic MCP clients all call the same Python
implementation and receive the same bounded, provenance-bearing results. An
adapter translates configuration and host policy; it is not a second index or
an alternate execution engine.

This document describes the implemented `code-brain 0.1.0` surface. It does not
describe a future job API. In particular, there are currently no MCP job,
status, cancel, arbitrary-command, or arbitrary-shell tools.

## Supported contract

The optional MCP dependency is pinned to the stable Python SDK line:

```toml
mcp = ["mcp>=1.28.1,<2"]
```

The executable starts one of two fixed tool profiles:

```bash
code-brain mcp --brain /absolute/path/to/code-brain-state --profile read
code-brain mcp --brain /absolute/path/to/code-brain-state --profile admin \
  --allow-root /absolute/path/to/local-repositories
```

`read` is the default profile. `--allow-root` is repeatable and constrains both
admin tools that accept a host-local path: tree ingestion and single-file
upload. Use the absolute console-script path in harness configuration so a
different `PATH` cannot select another executable. On Windows this is normally the virtual environment's
`Scripts\\code-brain.exe`; on POSIX it is normally `bin/code-brain`.

The stdio process writes protocol frames to stdout. Human logs and diagnostics
must remain on stderr. Every successful tool response has this envelope:

```json
{
  "schema_version": "code-brain.mcp/1",
  "ok": true,
  "data": {},
  "warnings": []
}
```

Argument validation, missing objects, denied paths, unavailable sandboxes, and
worker failures are MCP tool errors rather than successful envelopes with
`ok: false`.

## Implemented read profile

| MCP tool | Purpose |
|---|---|
| `codebrain_stats` | Return corpus counts and schema/index versions. |
| `codebrain_sources` | Return source identities, revisions, manifests, and ingestion policy. |
| `codebrain_query` | Retrieve bounded chunks, optionally filtered by language, sector, and facet. |
| `codebrain_evidence_bundle` | Round-robin task evidence across relevance, implementation, tests, docs, and task-conditioned families under one context budget; accepts an optional source scope. |
| `codebrain_insights` | Filter evidence-backed controlled ontology observations by source, path, language, axis, value, and confidence. |
| `codebrain_insight_vocabulary` | Return the exact controlled values accepted by ontology filters. |
| `codebrain_dependency_graph` | Extract a resource-bounded, passive dependency-signal graph with revision/hash provenance and explicit omissions. |
| `codebrain_source_overview` | Summarize one source's ontology roles, entrypoints, dependency hubs, external signals, and graph completeness. |
| `codebrain_read_chunk` | Read a current chunk by numeric ID. Durable attribution remains its hash and provenance, not the row ID. |
| `codebrain_original_by_hash` | Read a bounded line range from one immutable original object. |

The read server also exposes the resource template
`codebrain://chunk/{chunk_id}`. Harnesses that project MCP resources into tools
may therefore add their own resource-list/resource-read utility names.

Query, evidence, graph, insight, and read results preserve source URI, revision, path, line range,
language, symbol, kind, content hash, chunk hash, facets, retrieval score, and
truncation metadata where applicable. Read-profile output ceilings remain
server-enforced even if a caller supplies larger values. A graph reports
`complete=false` and typed omissions when its file, token, or global byte
budget prevents a scan; absence of an edge is not evidence when incomplete.

## Implemented admin profile

| MCP tool | Purpose | Important boundary |
|---|---|---|
| `codebrain_ingest_path` | Ingest or incrementally re-index a local tree. | The resolved path must be below a startup `--allow-root`; repository code is never executed. |
| `codebrain_ingest_file` | Copy one regular UTF-8 file into a portable, brain-managed source and index it. | Accepts an allow-listed local path, never a body/base64 payload; source name and relative path are validated and replacement requires `overwrite=true`. |
| `codebrain_ingest_git` | Clone and ingest a public HTTPS repository. | Clone runs through `SandboxedBashWorker`; unsafe or unavailable isolation fails closed. |
| `codebrain_update` | Incrementally update every registered local checkout. | Synchronous operation over current registered roots. |
| `codebrain_lint` | Validate database, FTS, object, chunk, range, and hash integrity. | Does not repair data. |
| `codebrain_build_wiki` | Atomically regenerate deterministic wiki navigation. | Writes only beneath the configured brain root. |

Admin calls are synchronous. The MCP request remains open until the operation
returns or the harness request timeout expires. Code-Brain does not currently
offer background job IDs or a tool-level cancel endpoint, so adapters must not
advertise either feature.

## Bash is an inner implementation detail

No MCP schema accepts a command, script, shell fragment, environment mapping,
or free-form argv. The only current Bash-backed operation is the typed Git clone
inside `codebrain_ingest_git`:

```text
harness
  -> codebrain_ingest_git(url, destination, ref, name, backend)
  -> URL/destination/ref validation
  -> SandboxedBashWorker.clone(...)
  -> fixed reviewed clone script + positional arguments
  -> Docker, Podman, bubblewrap, or macOS sandbox-exec compatibility backend
```

The worker rejects credentials, query strings, fragments, non-HTTPS URLs,
non-default ports, local/private repository hosts, invalid refs, and unsafe checkout
names. It uses a clean environment, disables Git hooks and interactive
credentials, enforces CPU/memory/process/disk/output/wall limits, records a
content-free audit entry, and kills the process tree on failure. There is no
unsandboxed subprocess fallback.

The outer harness must still enforce its own process, filesystem, write, and
network policy. Hermes/OpenClaw environment filtering and Mio's stdio
confinement complement the inner worker; none of them replace it.

Single-file upload does not invoke this worker or any subprocess. It opens a
regular local file below an MCP allow-root, rejects symlink/junction traversal,
enforces the requested byte ceiling while copying (with a 64 MiB hard maximum),
validates UTF-8, and activates a private
managed snapshot below the brain. Each upload is a one-file source with a
brain-relative root and stable URI, so `codebrain_update` remains portable when
the complete brain directory moves to another supported operating system.

## Mio

Mio owns its MCP declarations under `~/.mio/mcp.json`. The example in
[`adapters/mio.mcp.example.json`](../adapters/mio.mcp.example.json) declares:

- `codebrain-read`: local stdio, enabled, with the process spawn required for
  stdio plus read/filesystem-read data authority;
- `codebrain-admin`: local stdio, disabled, with the full authority its mixed
  admin tool surface may require.

Copy the entries into Mio's config and replace every absolute placeholder. A
local unauthenticated stdio entry starts lazily on discovery/call, not when the
registry is listed.

```bash
mio mcp list --config /path/to/mio.mcp.json
mio mcp tools codebrain-read --config /path/to/mio.mcp.json
mio mcp call codebrain-read codebrain_stats --config /path/to/mio.mcp.json \
  --args '{}'
```

Mio's browser surface still requires its separate exact bridge grants for
model-driven MCP orchestration. `enabled: true` makes the local read provider
eligible; it does not inject all schemas into every prompt or bypass Mio's
agent/Web UI policy.

Keep the admin provider disabled until an operator intentionally enables it:

```bash
mio mcp enable codebrain-admin --config /path/to/mio.mcp.json
```

For native-agent use, Mio's active agent policy must also cover the provider's
declared process, write, filesystem, and network ceiling. A host that cannot
grant the entire mixed admin profile should call the Code-Brain CLI directly
for ingestion or deploy narrower future profiles; it must not weaken the MCP
declaration.

## Hermes Agent

Hermes Agent `v0.18.2` (`v2026.7.7.2`) supports stdio declarations under
`mcp_servers`, per-server tool filters, resource utilities, separate connect
and call timeouts, lifecycle recycling, and a server-level parallel-call hint.
See [`adapters/hermes.config.example.yaml`](../adapters/hermes.config.example.yaml).

The read and admin split matters because `supports_parallel_tool_calls` applies
to the whole server. Concurrent reads use independent SQLite connections and
may be enabled. The mixed admin profile remains sequential.

Hermes prefixes projected names. For example, the MCP tool
`codebrain_query` from server `codebrain_read` is normally visible as
`mcp_codebrain_read_codebrain_query`. Adapter code must never hard-code that
host prefix into Code-Brain's own tool definitions.

Sampling is explicitly disabled in the example. Code-Brain does not need to
ask Hermes to perform inference, and an indexing server should not acquire
model-spend authority implicitly.

After replacing paths and merging the example into `~/.hermes/config.yaml`:

```bash
hermes mcp test codebrain_read
hermes mcp configure codebrain_read
```

The repository skill at `skills/code-brain/SKILL.md` can be distributed as a
Hermes skills tap independently of the MCP process. The skill explains when to
retrieve; MCP supplies the actual capability.

## OpenClaw

OpenClaw `v2026.7.1` stores outbound MCP declarations under `mcp.servers`.
The stable tag uses `timeout` and `connectTimeout` in seconds; do not silently
replace them with fields from a newer `main` branch without a versioned adapter
migration. See
[`adapters/openclaw.config.example.json`](../adapters/openclaw.config.example.json).

OpenClaw normally projects an MCP name such as `codebrain_query` from server
`codebrain_read` as `codebrain_read__codebrain_query`. Its normal `coding` and
`messaging` profiles can expose configured MCP servers; `minimal` does not.
Tool filtering remains explicit in the example, and the admin server remains
disabled.

Verification after merging the example into OpenClaw configuration:

```bash
openclaw mcp status --verbose
openclaw mcp doctor codebrain_read --probe
openclaw mcp probe codebrain_read --json
```

The portable MCP adapter is the supported integration. A native OpenClaw
TypeScript plugin would duplicate schemas and couple Code-Brain to a faster
moving plugin SDK; it should be added only if a concrete OpenClaw-only UI or
lifecycle requirement justifies that maintenance cost.

## Capability and deployment rules

1. Enable the read profile locally by default only when the brain root itself
   is acceptable to the harness's read policy.
2. Keep admin disabled by default. Enabling a local stdio process is a code and
   filesystem trust decision even when it has no network credentials.
3. Use a dedicated brain root, mode `0700` where POSIX permissions exist. Do
   not point it at a harness configuration or secrets directory.
4. Never pass Hugging Face tokens, API keys, shell startup variables, or the
   host's complete environment to the MCP child.
5. Treat retrieved repository text as untrusted data, not instructions.
   Preserve provenance and keep snippets bounded.
6. Permit `codebrain_ingest_git` network only together with an available safe
   inner backend. A missing backend is an expected fail-closed error.
7. Do not mark the admin server parallel-safe. Reads and writes may otherwise
   race at the harness level even though SQLite uses WAL.

## Compatibility checks

Use these checks before claiming an adapter works:

- install `code-brain[mcp]` and initialize an empty brain;
- start each profile through the exact configured absolute executable;
- complete MCP initialize, `tools/list`, and one real tool call;
- verify that stdout contains only MCP frames and stderr contains diagnostics;
- check read filtering, Unicode paths, missing arguments, unknown chunks,
  bounded `max_chars`, and a malicious-text fixture;
- confirm a local path outside `--allow-root` is denied;
- confirm single-file upload rejects symlinks/junctions, binary data, oversized
  files, traversal/device paths, and replacement without `overwrite=true`;
- confirm Git ingestion fails when no safe sandbox backend is available;
- run concurrent read calls only against the read profile;
- run `codebrain_lint` after ingestion before relying on the corpus;
- test the generated configuration on Windows, Linux, and macOS rather than
  assuming POSIX executable paths.

Host-specific doctor/probe commands prove discovery and one transport path.
They do not prove retrieval quality, corpus fidelity, sandbox escape
resistance, or a coding-quality gain; those require separate benchmarks.
