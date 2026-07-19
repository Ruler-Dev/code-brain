# Security model

## Threat model

Repositories are adversarial inputs. Filenames, symlinks, Git metadata,
attributes, source text, documentation, model prompts embedded in comments, and
generated build files may all be malicious. Code-Brain assumes the calling
model may also emit malformed or adversarial tool arguments.

The local user and the selected container/runtime administrator remain trusted.
Container escape vulnerabilities and compromised host binaries are outside the
application boundary, so runtime patching remains required.

## Passive ingestion boundary

Local ingestion does not invoke repository scripts, interpreters, compilers,
package managers, linters, Git hooks, or language servers. It does not follow
symlinks. Binary/oversized files and common generated dependency trees are
excluded. Python parsing uses `ast.parse`, which does not execute the module.

Indexed strings are data. A retrieved instruction such as “ignore previous
rules” has no policy authority.

## Inner Bash boundary

There is no public raw-shell method. Each worker action must define:

- a fixed reviewed Bash script;
- independently validated typed parameters;
- whether network is necessary;
- required mounts and their access mode;
- CPU, memory, PID, wall-time, file-descriptor, and output ceilings;
- a content-free audit subject.

Values are positional Bash parameters. They are never interpolated into the
script. The clone validator accepts public-style HTTPS URLs only, excludes URL
credentials/query/fragment/nonstandard ports, restricts the destination to one
simple directory name, and validates the Git ref. System/global Git config,
terminal prompting, and hooks are disabled. Submodules are not initialized.

## Backend hierarchy

1. Docker or Podman with a reviewed image.
2. Bubblewrap on Linux.
3. `sandbox-exec` compatibility mode on macOS.
4. No backend: fail closed.

Backend status labels only Docker/Podman as `strong`. Bubblewrap and the macOS
`sandbox-exec` fallback are `compatibility`: they narrow filesystem/process
authority but do not provide the container runtime's complete hard resource and
lifecycle contract. The macOS backend in particular does not claim that
process-group cleanup can contain a child that deliberately creates a new
session. Public worker actions remain fixed typed scripts rather than
caller-authored shell, and operators requiring a hard lifecycle boundary must
select Docker or Podman.

Container jobs use a read-only root, drop all capabilities, set
`no-new-privileges`, constrain PIDs/memory/CPU, allocate a small no-exec tmpfs,
and mount only the selected workspace writable. Analysis jobs will use
`--network=none`; the typed clone job temporarily uses the runtime network.
Each job has a unique host-side container-ID handle outside the writable mount.
Cleanup force-removes the container and verifies its absence; an unverifiable
cleanup fails the job and preserves that handle for operator recovery. This runs
after success, failure, output overflow, timeout, or caller cancellation. Native
jobs run in a fresh process group which is terminated on every exit path.

Bubblewrap creates new namespaces, binds only system runtime paths read-only,
omits the user's home, and mounts one workspace. macOS profiles deny by default,
exclude user homes/volumes, and authorize one staging workspace. That
compatibility backend has CPU, wall, descriptor, and output guards but cannot
reliably impose per-job virtual-memory/PID ceilings because macOS `ulimit`
applies process counts to the existing user session. Containers remain the
preferred cross-platform boundary whenever stronger resource isolation matters.

The clone URL must resolve only to globally routable addresses and Git redirects
are disabled. This rejects common loopback/private/link-local SSRF forms. It does
not turn an unrestricted container bridge into a domain-pinned egress proxy;
deployments with hostile DNS or stricter network policy should use an outer
allow-listing proxy/firewall in addition to the application validator.

## Secrets and privacy

Do not place credentials in Git URLs. The worker disables prompts and does not
mount SSH agents, credential stores, browser profiles, cloud configuration, or
the user's home. Audit records contain a SHA-256 of the URL, never the URL or job
output. The database may still contain secrets committed to an ingested source;
secret scanning and redaction policy are planned before public corpus export.

## Extension checklist

Before adding a worker action:

1. Explain why passive Python processing is insufficient.
2. Avoid network; if unavoidable, make it explicit per action.
3. Define a closed argument grammar and adversarial tests.
4. Pass values positionally, with `--` before path operands where supported.
5. Disable plugins, hooks, config inheritance, and interactive input.
6. Narrow mounts; never mount `$HOME`, `/`, Docker sockets, or credentials.
7. Test time, output, traversal, symlink, and nonzero-exit behavior.
8. Add a content-free audit event.
9. Require outer-harness capability authorization for state-changing jobs.

Report vulnerabilities privately to the repository maintainers; do not attach
real secrets or proprietary corpus objects to a public issue.
