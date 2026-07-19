from __future__ import annotations

import codecs
import re
from pathlib import Path

from . import upload
from .config import BrainPaths
from .graph import DEFAULT_MAX_GRAPH_SCAN_BYTES, DependencyGraph, build_dependency_graph
from .ingest import (
    DEFAULT_MAX_FILE_BYTES,
    DEFAULT_MAX_FILES,
    DEFAULT_MAX_TOTAL_BYTES,
    RepositoryIngester,
)
from .lint import lint_store
from .models import IngestReport, InsightRecord, SearchHit
from .ontology import controlled_vocabulary
from .overview import SourceOverview, build_repository_overview
from .retrieval import EvidenceBundle, retrieve_evidence_bundle
from .store import BrainStore
from .wiki import WikiBuilder

MAX_QUERY_CHARS = 4_096
MAX_ORIGINAL_CHARS = 10_000_000
_LINE_BREAK_RE = re.compile(r"\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]")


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

    def ingest_file(
        self,
        source: str | Path,
        *,
        name: str,
        relative_path: str | None = None,
        max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
        overwrite: bool = False,
    ) -> IngestReport:
        """Copy one regular UTF-8 file into a portable, brain-managed source."""

        return upload.ingest_file(
            self,
            source,
            name=name,
            relative_path=relative_path,
            max_file_bytes=max_file_bytes,
            overwrite=overwrite,
        )

    def update(self, *, force: bool = False) -> list[IngestReport]:
        reports: list[IngestReport] = []
        for source in self.store.source_rows():
            root_path = source["root_path"]
            if root_path:
                source_name = str(source["name"])
                source_kind = str(source["kind"])
                if source_kind == "upload":
                    root = upload.managed_upload_root(self.paths, source_name)
                    if str(root_path) != self.paths.store_source_path(root):
                        raise ValueError("managed upload has an invalid stored root path")
                    if str(source["uri"]) != upload.upload_source_uri(source_name):
                        raise ValueError("managed upload has an invalid source URI")
                    upload.validate_managed_upload_source(root)
                else:
                    root = self.paths.resolve_source_path(str(root_path))
                stored_commit = str(source["git_commit"]) if source["git_commit"] else None
                current_commit = self._detached_git_head(root) or stored_commit
                reports.append(
                    self.ingest(
                        root,
                        name=source_name,
                        source_uri=str(source["uri"]),
                        kind=source_kind,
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
        source: str | None = None,
        language: str | None = None,
        sector: str | None = None,
        facet: str | None = None,
        limit: int = 8,
        max_chars: int = 12_000,
    ) -> list[SearchHit]:
        if not query.strip():
            raise ValueError("query must not be empty")
        if len(query) > MAX_QUERY_CHARS:
            raise ValueError(f"query exceeds the {MAX_QUERY_CHARS}-character limit")
        for label, value in (
            ("source", source),
            ("language", language),
            ("sector", sector),
            ("facet", facet),
        ):
            if value is not None and not value.strip():
                raise ValueError(f"{label} filter must not be empty")
        if max_chars < 1:
            raise ValueError("max_chars must be positive")
        if limit < 1:
            raise ValueError("limit must be positive")
        hits = self.store.search(
            query,
            source=source,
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

    def evidence_bundle(
        self,
        task: str,
        *,
        source: str | None = None,
        language: str | None = None,
        sector: str | None = None,
        limit: int = 12,
        max_chars: int = 12_000,
        per_family_candidates: int = 4,
    ) -> EvidenceBundle:
        """Retrieve diverse task evidence under one hard context budget."""

        return retrieve_evidence_bundle(
            self,
            task,
            source=source,
            language=language,
            sector=sector,
            limit=limit,
            max_chars=max_chars,
            per_family_candidates=per_family_candidates,
        )

    def dependency_graph(
        self,
        *,
        source: str | None = None,
        max_files: int = 20_000,
        max_edges: int = 200_000,
        max_scan_bytes: int = DEFAULT_MAX_GRAPH_SCAN_BYTES,
    ) -> DependencyGraph:
        """Build a passive, revision-bound dependency-signal graph."""

        return build_dependency_graph(
            self.store,
            source=source,
            max_files=max_files,
            max_edges=max_edges,
            max_scan_bytes=max_scan_bytes,
        )

    def source_overview(
        self,
        source: str,
        *,
        hub_limit: int = 12,
        dependency_limit: int = 40,
        max_files: int = 20_000,
        max_edges: int = 200_000,
        max_scan_bytes: int = DEFAULT_MAX_GRAPH_SCAN_BYTES,
    ) -> SourceOverview:
        """Summarize one indexed source and its dependency signals."""

        return build_repository_overview(
            self.store,
            source,
            hub_limit=hub_limit,
            dependency_limit=dependency_limit,
            max_files=max_files,
            max_edges=max_edges,
            max_scan_bytes=max_scan_bytes,
        )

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

    def insights(
        self,
        *,
        source: str | None = None,
        path: str | None = None,
        language: str | None = None,
        axis: str | None = None,
        value: str | None = None,
        min_confidence: float = 0.0,
        limit: int = 1_000,
    ) -> list[InsightRecord]:
        return self.store.insights(
            source=source,
            relative_path=path,
            language=language,
            axis=axis,
            value=value,
            min_confidence=min_confidence,
            limit=limit,
        )

    @staticmethod
    def insight_vocabulary() -> dict[str, tuple[str, ...]]:
        return controlled_vocabulary()

    def original_by_hash(
        self,
        sha256: str,
        *,
        start_line: int = 1,
        end_line: int | None = None,
        max_chars: int = 12_000,
    ) -> dict[str, object]:
        """Return a bounded range from an immutable UTF-8 object."""

        if start_line < 1:
            raise ValueError("start_line must be positive")
        if not 1 <= max_chars <= MAX_ORIGINAL_CHARS:
            raise ValueError(f"max_chars must be between 1 and {MAX_ORIGINAL_CHARS}")
        if end_line is not None and end_line < start_line:
            raise ValueError("end_line must not precede start_line")

        object_path = self.store.object_path(sha256)
        decoder = codecs.getincrementaldecoder("utf-8")("strict")
        current_line = 1
        original_line_count = 0
        selected_line_started = False
        selected_lines = 0
        full_char_count = 0
        output_chars = 0
        output: list[str] = []
        pending_carriage_return = ""

        def append_output(value: str) -> None:
            nonlocal output_chars
            remaining = max_chars - output_chars
            if remaining > 0:
                selected = value[:remaining]
                output.append(selected)
                output_chars += len(selected)

        def line_is_selected() -> bool:
            return current_line >= start_line and (end_line is None or current_line <= end_line)

        def begin_selected_line() -> None:
            nonlocal selected_line_started, selected_lines, full_char_count
            if selected_line_started or not line_is_selected():
                return
            if selected_lines:
                full_char_count += 1
                append_output("\n")
            selected_lines += 1
            selected_line_started = True

        def consume_text(value: str) -> None:
            nonlocal current_line, original_line_count, selected_line_started
            nonlocal full_char_count
            cursor = 0
            for match in _LINE_BREAK_RE.finditer(value):
                segment = value[cursor : match.start()]
                if segment:
                    original_line_count = max(original_line_count, current_line)
                    begin_selected_line()
                    if line_is_selected():
                        full_char_count += len(segment)
                        append_output(segment)
                original_line_count = max(original_line_count, current_line)
                begin_selected_line()
                current_line += 1
                selected_line_started = False
                cursor = match.end()
            segment = value[cursor:]
            if segment:
                original_line_count = max(original_line_count, current_line)
                begin_selected_line()
                if line_is_selected():
                    full_char_count += len(segment)
                    append_output(segment)

        try:
            with object_path.open("rb") as stream:
                while block := stream.read(64 * 1024):
                    decoded = decoder.decode(block)
                    if pending_carriage_return:
                        decoded = pending_carriage_return + decoded
                        pending_carriage_return = ""
                    if decoded.endswith("\r"):
                        pending_carriage_return = "\r"
                        decoded = decoded[:-1]
                    if decoded:
                        consume_text(decoded)
                decoded = decoder.decode(b"", final=True)
        except UnicodeDecodeError as error:
            raise ValueError("object is not UTF-8 text") from error
        if pending_carriage_return:
            decoded = pending_carriage_return + decoded
        if decoded:
            consume_text(decoded)

        if start_line > original_line_count:
            raise ValueError("start_line exceeds the original's line count")
        requested_end = min(end_line or original_line_count, original_line_count)
        text = "".join(output)
        truncated = len(text) < full_char_count
        if truncated:
            returned_lines = max(1, len(text.splitlines()))
            actual_end = min(requested_end, start_line + returned_lines - 1)
        else:
            actual_end = requested_end
        return {
            "sha256": sha256,
            "start_line": start_line,
            "end_line": actual_end,
            "text": text,
            "truncated": truncated,
            "full_char_count": full_char_count,
            "original_line_count": original_line_count,
        }

    def lint(self) -> dict[str, object]:
        return lint_store(self.store)

    def stats(self) -> dict[str, object]:
        return self.store.stats()

    def sources(self) -> list[dict[str, object]]:
        return self.store.sources()
