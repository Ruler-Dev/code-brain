from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from .graph import (
    DEFAULT_MAX_GRAPH_SCAN_BYTES,
    DependencyEdge,
    _build_dependency_graph,
    _validate_graph_limits,
)
from .languages import EXECUTABLE_LANGUAGES

if TYPE_CHECKING:
    from .store import BrainStore

OVERVIEW_FORMAT_VERSION = "repository-overview-1"

_ENTRYPOINT_STEMS = {"__main__", "app", "cli", "index", "main", "server"}


@dataclass(frozen=True, slots=True)
class SourceOverview:
    version: str
    source: str
    revision: str
    files: int
    chunks: int
    languages: dict[str, int]
    sectors: dict[str, int]
    facets: dict[str, int]
    artifact_roles: dict[str, int]
    entrypoints: tuple[str, ...]
    internal_edges: int
    unresolved_edges: int
    case_mismatch_edges: int
    graph_complete: bool
    graph_scanned_bytes: int
    graph_omissions: int
    inbound_hubs: tuple[dict[str, object], ...]
    outbound_hubs: tuple[dict[str, object], ...]
    external_dependencies: tuple[dict[str, object], ...]

    def as_dict(self) -> dict[str, object]:
        return {
            "version": self.version,
            "source": self.source,
            "revision": self.revision,
            "files": self.files,
            "chunks": self.chunks,
            "languages": self.languages,
            "sectors": self.sectors,
            "facets": self.facets,
            "artifact_roles": self.artifact_roles,
            "entrypoints": list(self.entrypoints),
            "internal_edges": self.internal_edges,
            "unresolved_edges": self.unresolved_edges,
            "case_mismatch_edges": self.case_mismatch_edges,
            "graph_complete": self.graph_complete,
            "graph_scanned_bytes": self.graph_scanned_bytes,
            "graph_omissions": self.graph_omissions,
            "inbound_hubs": list(self.inbound_hubs),
            "outbound_hubs": list(self.outbound_hubs),
            "external_dependencies": list(self.external_dependencies),
        }


def _is_entrypoint(path: str, language: str) -> bool:
    pure = PurePosixPath(path)
    return language in EXECUTABLE_LANGUAGES and pure.stem.lower() in _ENTRYPOINT_STEMS


def _dependency_family(edge: DependencyEdge) -> str:
    target = edge.target
    if target.startswith("/"):
        return ""
    if edge.language == "rust" and target.startswith(("crate::", "self::", "super::")):
        return ""
    if target.startswith("@"):
        return "/".join(target.split("/")[:2])
    if edge.language in {"javascript", "typescript", "vue", "svelte"}:
        return target.split("/", maxsplit=1)[0]
    if edge.language == "python":
        return target.lstrip(".").split(".", maxsplit=1)[0]
    if edge.language in {"java", "kotlin", "csharp"}:
        return target.split(".", maxsplit=1)[0]
    if edge.language == "rust":
        return target.split("::", maxsplit=1)[0]
    return target


def _rank_counts(counts: Counter[str], *, limit: int) -> tuple[dict[str, object], ...]:
    return tuple(
        {"path": path, "edges": count}
        for path, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:limit]
    )


def build_repository_overview(
    store: BrainStore,
    source: str,
    *,
    hub_limit: int = 12,
    dependency_limit: int = 40,
    max_files: int = 20_000,
    max_edges: int = 200_000,
    max_scan_bytes: int = DEFAULT_MAX_GRAPH_SCAN_BYTES,
) -> SourceOverview:
    if hub_limit < 1 or dependency_limit < 1:
        raise ValueError("overview limits must be positive")
    _validate_graph_limits(max_files, max_edges, max_scan_bytes)
    source_rows, rows = store.architecture_snapshot(source, max_files=max_files)
    source_metadata = next((item for item in source_rows if item["name"] == source), None)
    if source_metadata is None:
        raise ValueError(f"unknown source: {source}")
    languages: Counter[str] = Counter()
    sectors: Counter[str] = Counter()
    facets: Counter[str] = Counter()
    roles: Counter[str] = Counter()
    entrypoints: list[str] = []
    for row in rows:
        path = str(row["relative_path"])
        language = str(row["language"])
        languages[language] += 1
        sectors[str(row["sector"])] += 1
        facets.update(str(value) for value in json.loads(str(row["facets_json"])))
        artifact_roles = str(row["artifact_roles"] or "").split("\x1f")
        roles.update(value for value in artifact_roles if value)
        if _is_entrypoint(path, language):
            entrypoints.append(path)
    chunks = sum(int(row["chunk_count"]) for row in rows)
    graph = _build_dependency_graph(
        store,
        source_rows,
        rows,
        max_files=max_files,
        max_edges=max_edges,
        max_scan_bytes=max_scan_bytes,
    )
    inbound: Counter[str] = Counter()
    outbound: Counter[str] = Counter()
    external: Counter[str] = Counter()
    internal_edges = 0
    case_mismatch_edges = 0
    unresolved_edges = 0
    for edge in graph.edges:
        if edge.resolved_path:
            internal_edges += 1
            outbound[edge.source_path] += 1
            inbound[edge.resolved_path] += 1
        elif edge.casefold_candidate:
            case_mismatch_edges += 1
        else:
            unresolved_edges += 1
            family = _dependency_family(edge)
            if family and not family.startswith("."):
                external[family] += 1
    external_ranked = tuple(
        {"name": name, "references": count}
        for name, count in sorted(external.items(), key=lambda item: (-item[1], item[0]))[
            :dependency_limit
        ]
    )
    return SourceOverview(
        version=OVERVIEW_FORMAT_VERSION,
        source=source,
        revision=str(source_metadata["revision"]),
        files=len(rows),
        chunks=chunks,
        languages=dict(sorted(languages.items())),
        sectors=dict(sorted(sectors.items())),
        facets=dict(sorted(facets.items())),
        artifact_roles=dict(sorted(roles.items())),
        entrypoints=tuple(sorted(entrypoints)),
        internal_edges=internal_edges,
        unresolved_edges=unresolved_edges,
        case_mismatch_edges=case_mismatch_edges,
        graph_complete=not graph.omissions,
        graph_scanned_bytes=graph.scanned_bytes,
        graph_omissions=len(graph.omissions),
        inbound_hubs=_rank_counts(inbound, limit=hub_limit),
        outbound_hubs=_rank_counts(outbound, limit=hub_limit),
        external_dependencies=external_ranked,
    )
