from __future__ import annotations

import re
from pathlib import Path

from .config import BrainPaths
from .ingest import (
    DEFAULT_MAX_FILE_BYTES,
    DEFAULT_MAX_FILES,
    DEFAULT_MAX_TOTAL_BYTES,
    RepositoryIngester,
)
from .lint import lint_store
from .models import IngestReport, SearchHit
from .store import BrainStore
from .wiki import WikiBuilder


class Brain:
    """Stable facade used by CLIs and outer harness adapters."""

    def __init__(self, root: str | Path):
        self.paths = BrainPaths.at(root)
        self.store = BrainStore(self.paths)

    def ingest(
        self,
        source: str | Path,
        *,
        name: str | None = None,
        max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
        max_files: int = DEFAULT_MAX_FILES,
        max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
        source_uri: str | None = None,
        kind: str = "path",
        source_revision: str | None = None,
        remote_url: str | None = None,
        git_ref: str | None = None,
        git_commit: str | None = None,
        force: bool = False,
    ) -> IngestReport:
        return RepositoryIngester(
            self.store,
            max_file_bytes=max_file_bytes,
            max_files=max_files,
            max_total_bytes=max_total_bytes,
        ).ingest_path(
            source,
            name=name,
            source_uri=source_uri,
            kind=kind,
            source_revision=source_revision,
            remote_url=remote_url,
            git_ref=git_ref,
            git_commit=git_commit,
            force=force,
        )

    def update(self, *, force: bool = False) -> list[IngestReport]:
        reports: list[IngestReport] = []
        for source in self.store.source_rows():
            root_path = source["root_path"]
            if root_path:
                root = self.paths.resolve_source_path(str(root_path))
                stored_commit = str(source["git_commit"]) if source["git_commit"] else None
                current_commit = self._detached_git_head(root) or stored_commit
                reports.append(
                    self.ingest(
                        root,
                        name=str(source["name"]),
                        source_uri=str(source["uri"]),
                        kind=str(source["kind"]),
                        source_revision=current_commit,
                        remote_url=(str(source["remote_url"]) if source["remote_url"] else None),
                        git_ref=str(source["git_ref"]) if source["git_ref"] else None,
                        git_commit=current_commit,
                        max_file_bytes=int(source["max_file_bytes"]),
                        max_files=int(source["max_files"]),
                        max_total_bytes=int(source["max_total_bytes"]),
                        force=force,
                    )
                )
        return reports

    @staticmethod
    def _detached_git_head(root: Path) -> str | None:
        """Read the immutable checkout identity without invoking repository tooling."""

        head = root / ".git" / "HEAD"
        try:
            if head.is_symlink() or not head.is_file():
                return None
            value = head.read_text(encoding="ascii").strip()
        except (OSError, UnicodeError):
            return None
        return value if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", value) else None

    def query(
        self,
        query: str,
        *,
        language: str | None = None,
        sector: str | None = None,
        facet: str | None = None,
        limit: int = 8,
        max_chars: int = 12_000,
    ) -> list[SearchHit]:
        if max_chars < 1:
            raise ValueError("max_chars must be positive")
        if limit < 1:
            raise ValueError("limit must be positive")
        hits = self.store.search(
            query,
            language=language,
            sector=sector,
            facet=facet,
            limit=min(100, limit * 4),
        )
        selected: list[SearchHit] = []
        seen: set[tuple[str, str, int, int, str]] = set()
        used = 0
        for hit in hits:
            key = (
                hit.source_uri,
                hit.relative_path,
                hit.start_line,
                hit.end_line,
                hit.chunk_hash,
            )
            if key in seen:
                continue
            seen.add(key)
            remaining = max_chars - used
            if remaining <= 0:
                break
            if len(hit.snippet) > remaining:
                if selected:
                    break
                hit = self.limit_hit(hit, remaining)
            selected.append(hit)
            used += len(hit.snippet)
            if len(selected) >= limit:
                break
        return selected

    @staticmethod
    def limit_hit(hit: SearchHit, max_chars: int) -> SearchHit:
        if max_chars < 1:
            raise ValueError("max_chars must be positive")
        if len(hit.snippet) <= max_chars:
            return hit
        snippet = hit.snippet[:max_chars]
        returned_lines = max(1, len(snippet.splitlines()))
        effective_end = min(hit.end_line, hit.start_line + returned_lines - 1)
        return SearchHit(
            chunk_id=hit.chunk_id,
            source=hit.source,
            source_uri=hit.source_uri,
            source_revision=hit.source_revision,
            relative_path=hit.relative_path,
            language=hit.language,
            sector=hit.sector,
            complexity=hit.complexity,
            symbol=hit.symbol,
            kind=hit.kind,
            start_line=hit.start_line,
            end_line=effective_end,
            score=hit.score,
            snippet=snippet,
            content_hash=hit.content_hash,
            chunk_hash=hit.chunk_hash,
            facets=hit.facets,
            truncated=True,
            full_char_count=hit.full_char_count,
        )

    def build_wiki(self) -> dict[str, int]:
        return WikiBuilder(self.store).build()

    def original_by_hash(
        self,
        sha256: str,
        *,
        start_line: int = 1,
        end_line: int | None = None,
        max_chars: int = 12_000,
    ) -> dict[str, object]:
        """Return a bounded range from an immutable UTF-8 object."""

        if start_line < 1 or max_chars < 1:
            raise ValueError("start_line and max_chars must be positive")
        if end_line is not None and end_line < start_line:
            raise ValueError("end_line must not precede start_line")
        raw = self.store.read_object(sha256)
        try:
            lines = raw.decode("utf-8").splitlines()
        except UnicodeDecodeError as error:
            raise ValueError("object is not UTF-8 text") from error
        if start_line > len(lines):
            raise ValueError("start_line exceeds the original's line count")
        requested_end = min(end_line or len(lines), len(lines))
        full = "\n".join(lines[start_line - 1 : requested_end])
        text = full[:max_chars]
        returned_lines = max(1, len(text.splitlines()))
        actual_end = min(requested_end, start_line + returned_lines - 1)
        return {
            "sha256": sha256,
            "start_line": start_line,
            "end_line": actual_end,
            "text": text,
            "truncated": len(text) < len(full),
            "full_char_count": len(full),
            "original_line_count": len(lines),
        }

    def lint(self) -> dict[str, object]:
        return lint_store(self.store)

    def stats(self) -> dict[str, object]:
        return self.store.stats()

    def sources(self) -> list[dict[str, object]]:
        return self.store.sources()
