from __future__ import annotations

import re
from urllib.parse import quote

from .brain import Brain
from .models import IngestReport
from .sandbox import SandboxedBashWorker, SandboxResult


def ingest_git(
    brain: Brain,
    *,
    url: str,
    destination: str,
    ref: str = "main",
    name: str | None = None,
    backend: str | None = None,
    image: str = "code-brain-worker:0.1.0",
    max_file_bytes: int = 2_000_000,
    max_files: int = 100_000,
    max_total_bytes: int = 2_000_000_000,
) -> tuple[IngestReport, SandboxResult]:
    worker = SandboxedBashWorker(
        brain.paths.sources,
        image=image,
        backend=backend,
    )
    checkout, result = worker.clone(url, destination=destination, ref=ref)
    head = (checkout / ".git" / "HEAD").read_text(encoding="ascii").strip()
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", head):
        raise ValueError("sandbox checkout does not have a detached commit HEAD")
    identity_uri = f"{url}#code-brain-ref={quote(ref, safe='')}"
    report = brain.ingest(
        checkout,
        name=name or destination,
        source_uri=identity_uri,
        kind="git",
        source_revision=head,
        remote_url=url,
        git_ref=ref,
        git_commit=head,
        max_file_bytes=max_file_bytes,
        max_files=max_files,
        max_total_bytes=max_total_bytes,
    )
    return report, result
