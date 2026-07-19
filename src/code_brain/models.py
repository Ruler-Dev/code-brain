from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

EvidenceOrigin = Literal["content", "metadata", "path"]


@dataclass(frozen=True, slots=True)
class InsightEvidence:
    """A bounded pointer to the deterministic observation behind an insight."""

    origin: EvidenceOrigin
    signal: str
    start_line: int | None = None
    end_line: int | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "origin": self.origin,
            "signal": self.signal,
            "start_line": self.start_line,
            "end_line": self.end_line,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> InsightEvidence:
        origin = value.get("origin")
        if origin not in {"content", "metadata", "path"}:
            raise ValueError(f"invalid insight evidence origin: {origin!r}")
        signal = value.get("signal")
        if not isinstance(signal, str):
            raise ValueError("insight evidence signal must be a string")
        start_line = value.get("start_line")
        end_line = value.get("end_line")
        if start_line is not None and (
            not isinstance(start_line, int) or isinstance(start_line, bool)
        ):
            raise ValueError("insight evidence start_line must be an integer or null")
        if end_line is not None and (not isinstance(end_line, int) or isinstance(end_line, bool)):
            raise ValueError("insight evidence end_line must be an integer or null")
        return cls(origin, signal, start_line, end_line)


@dataclass(frozen=True, slots=True)
class Insight:
    """One controlled-vocabulary observation extracted from a single file."""

    axis: str
    value: str
    confidence: float
    evidence: tuple[InsightEvidence, ...]
    extractor: str
    version: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "axis": self.axis,
            "value": self.value,
            "confidence": self.confidence,
            "evidence": [item.as_dict() for item in self.evidence],
            "extractor": self.extractor,
            "version": self.version,
        }


@dataclass(frozen=True, slots=True)
class InsightRecord:
    """A persisted insight together with its immutable file provenance."""

    insight_id: int
    file_id: int
    source: str
    source_uri: str
    source_revision: str
    relative_path: str
    language: str
    axis: str
    value: str
    confidence: float
    evidence: tuple[InsightEvidence, ...]
    extractor: str
    version: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "insight_id": self.insight_id,
            "file_id": self.file_id,
            "source": self.source,
            "source_uri": self.source_uri,
            "source_revision": self.source_revision,
            "path": self.relative_path,
            "language": self.language,
            "axis": self.axis,
            "value": self.value,
            "confidence": self.confidence,
            "evidence": [item.as_dict() for item in self.evidence],
            "extractor": self.extractor,
            "version": self.version,
        }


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
    insights: tuple[Insight, ...] = field(default_factory=tuple)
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
