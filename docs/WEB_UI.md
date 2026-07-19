# Local web UI security design

Code-Brain's web UI is a dependency-free, local control surface for retrieval and ingestion. It is not a remote service and must never be exposed through a public bind address, reverse proxy, tunnel, port forward, or shared host.

## Trust boundary

The browser is untrusted input. It can submit only bounded, typed application requests:

```text
Browser on loopback
  ├─ GET query / stats / public source metadata
  ├─ POST one UTF-8 file
  └─ POST {url, destination, ref, name}
         ↓ strict schema validation
     GitIngestRequest
         ↓ no command or argv field exists
     git_ingest.ingest_git
         ↓ fixed clone workflow
     SandboxedBashWorker
```

Neither the HTTP handler nor JavaScript constructs or executes a shell command. Git ingestion calls the typed `ingest_git` API, which delegates its fixed workflow to the existing sandboxed Bash worker. Raw Bash, arguments, environment variables, mounts, sandbox options, and arbitrary destination paths are not part of the web contract.

## Network and browser controls

- `create_server` rejects every non-loopback bind address. The default is `127.0.0.1:8765`; IPv6 loopback is supported explicitly.
- Each request must carry a loopback `Host` header with the actual listening port. This reduces DNS-rebinding exposure.
- Mutation requests require an unpredictable synchronizer token in `X-Code-Brain-CSRF`. The UI obtains it from the same-origin session endpoint. When a browser sends `Origin`, it must be HTTP, loopback, and the exact listening port.
- No CORS headers are emitted and `OPTIONS` preflight is rejected. Browser credentials are not accepted or needed.
- Every response sets a restrictive Content Security Policy, same-origin resource policies, frame denial, MIME sniffing denial, no-referrer, and a restrictive permissions policy.
- Static resources are served from a fixed allowlist; paths supplied by the requester are never resolved on disk.
- The server deliberately exposes only public source metadata. Local source paths, stored source URIs, and remote Git URLs (which can contain credentials) are omitted.

The synchronizer token protects browser mutations from cross-site request forgery; it is not user authentication. Any local process running as the user can generally access local files or loopback and is outside this UI's threat model.

## Data handling and limits

| Route | Method | Limit | Behavior |
| --- | --- | ---: | --- |
| `/api/session` | GET | none | Returns the per-process CSRF token and UI limits. |
| `/api/stats` | GET | none | Returns aggregate local index statistics. |
| `/api/sources` | GET | none | Returns a path-free metadata projection. |
| `/api/query` | GET | 500 query characters by default | Returns at most 20 bounded excerpts; optional source/language/sector/facet scope. |
| `/api/upload` | POST multipart | 2 MB file / 2.2 MB request by default | Accepts exactly one UTF-8 text file and an optional source name. |
| `/api/ingest-git` | POST JSON | 16 KB by default | Accepts only `url`, `destination`, `ref`, and optional `name`. |

Uploads are never interpreted as HTML and archives are never extracted. Filenames are reduced to a portable leaf name, Windows device names are neutralized, storage directories are random, and POSIX modes are restricted where supported. A failed ingest removes its temporary upload directory. Mutation operations are serialized to avoid concurrent changes to the same store.

API output is JSON. The fixed HTML shell contains no source-controlled dynamic values. The browser creates nodes with `createElement` and assigns untrusted strings only through `textContent`; it never calls `innerHTML`, `insertAdjacentHTML`, `document.write`, or dynamic script evaluation.

## Cross-platform operation

The server and UI use only Python's standard library and run on macOS, Linux, and Windows. The sandbox backend remains responsible for providing the strong or compatibility isolation policy appropriate to each platform. If no approved backend is available, Git ingestion fails closed with HTTP 503; it does not fall back to unsandboxed execution.

Run the vertical slice through the canonical CLI:

```bash
code-brain web --brain .code-brain --host 127.0.0.1 --port 8765
```

`python -m code_brain.web` remains an equivalent module entry point.

Open `http://127.0.0.1:8765/`. Remote access and TLS termination are intentionally unsupported.

## Mio integration contract

The Mio outer harness should start Code-Brain as a child process with an explicit brain directory and a loopback port, wait for `/api/session`, and open the loopback URL. Process shutdown must terminate the child and close the server. Mio should not proxy the UI and should never convert UI fields into a shell string.

Mio can use the same `code-brain web` entry point. The standalone surface is
already wired to the stable `Brain` facade and managed-upload contract; Mio
must own child lifecycle and product navigation rather than proxying or
reimplementing the HTTP API.
