from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True, slots=True)
class Chunk:
    ordinal: int
    symbol: str | None
    kind: str
    start_line: int
    end_line: int
    text: str


@dataclass(frozen=True, slots=True)
class FileRecord:
    path: Path
    relative_path: str
    language: str
    sector: str
    complexity: float
    facets: tuple[str, ...]
    content: str
    content_hash: str
    line_count: int
    chunks: tuple[Chunk, ...] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class SearchHit:
    chunk_id: int
    source: str
    source_uri: str
    source_revision: str
    relative_path: str
    language: str
    sector: str
    complexity: float
    symbol: str | None
    kind: str
    start_line: int
    end_line: int
    score: float
    snippet: str
    content_hash: str
    chunk_hash: str
    facets: tuple[str, ...]
    truncated: bool
    full_char_count: int

    @property
    def citation(self) -> str:
        return f"{self.source}:{self.relative_path}:L{self.start_line}-L{self.end_line}"

    def as_dict(self) -> dict[str, Any]:
        return {
            "chunk_id": self.chunk_id,
            "citation": self.citation,
            "source": self.source,
            "source_uri": self.source_uri,
            "source_revision": self.source_revision,
            "path": self.relative_path,
            "language": self.language,
            "sector": self.sector,
            "complexity": self.complexity,
            "symbol": self.symbol,
            "kind": self.kind,
            "start_line": self.start_line,
            "end_line": self.end_line,
            "score": self.score,
            "snippet": self.snippet,
            "content_hash": self.content_hash,
            "chunk_hash": self.chunk_hash,
            "facets": list(self.facets),
            "truncated": self.truncated,
            "full_char_count": self.full_char_count,
        }


@dataclass(frozen=True, slots=True)
class IngestReport:
    source_id: int
    source_name: str
    revision: str
    scanned: int
    indexed: int
    unchanged: int
    removed: int
    skipped: int
    chunks: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "source_name": self.source_name,
            "revision": self.revision,
            "scanned": self.scanned,
            "indexed": self.indexed,
            "unchanged": self.unchanged,
            "removed": self.removed,
            "skipped": self.skipped,
            "chunks": self.chunks,
        }
