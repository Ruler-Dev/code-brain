from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .brain import Brain
    from .models import SearchHit

RETRIEVAL_POLICY_VERSION = "evidence-bundle-2"
MAX_TASK_CHARS = 4_096

_FAMILY_SIGNALS: dict[str, tuple[str, ...]] = {
    "architecture": ("architecture", "design", "dependency", "refactor", "repository"),
    "performance": (
        "benchmark",
        "cache",
        "inference",
        "latency",
        "memory",
        "performance",
        "prefill",
        "throughput",
    ),
    "ui-aesthetics": (
        "accessibility",
        "animation",
        "component",
        "css",
        "frontend",
        "layout",
        "responsive",
        "theme",
        "three.js",
        "ui",
    ),
    "error-handling": ("bug", "crash", "error", "exception", "failure", "fix", "recover"),
    "concurrency": ("async", "concurrency", "deadlock", "lock", "parallel", "race", "thread"),
    "build-tooling": ("build", "ci", "dependency", "install", "package", "release", "version"),
    "api-design": ("api", "endpoint", "graphql", "http", "protocol", "rpc", "schema"),
    "data-modeling": ("database", "migration", "model", "persistence", "schema", "sql"),
    "reverse-engineering": ("abi", "binary", "decompile", "disassemble", "opcode", "reverse"),
    "scripting": ("automation", "bash", "powershell", "script", "shell"),
}


@dataclass(frozen=True, slots=True)
class EvidenceHit:
    family: str
    hit: SearchHit

    def as_dict(self) -> dict[str, object]:
        return {"family": self.family, **self.hit.as_dict()}


@dataclass(frozen=True, slots=True)
class EvidenceBundle:
    policy_version: str
    task: str
    source: str | None
    language: str | None
    sector: str | None
    requested_families: tuple[str, ...]
    hits: tuple[EvidenceHit, ...]
    max_chars: int
    used_chars: int

    def as_dict(self) -> dict[str, object]:
        return {
            "policy_version": self.policy_version,
            "task": self.task,
            "scope": {
                "source": self.source,
                "language": self.language,
                "sector": self.sector,
            },
            "requested_families": list(self.requested_families),
            "hits": [item.as_dict() for item in self.hits],
            "max_chars": self.max_chars,
            "used_chars": self.used_chars,
        }


def plan_evidence_families(task: str) -> tuple[str, ...]:
    normalized = task.casefold()
    families = ["implementation", "testing", "documentation"]
    families.extend(
        family
        for family, signals in _FAMILY_SIGNALS.items()
        if any(re.search(rf"(?<!\w){re.escape(signal)}(?!\w)", normalized) for signal in signals)
    )
    return tuple(dict.fromkeys(families))


def retrieve_evidence_bundle(
    brain: Brain,
    task: str,
    *,
    source: str | None = None,
    language: str | None = None,
    sector: str | None = None,
    limit: int = 12,
    max_chars: int = 12_000,
    per_family_candidates: int = 4,
) -> EvidenceBundle:
    task = task.strip()
    if not task:
        raise ValueError("task must not be empty")
    if len(task) > MAX_TASK_CHARS:
        raise ValueError(f"task exceeds the {MAX_TASK_CHARS}-character limit")
    for label, value in (("source", source), ("language", language), ("sector", sector)):
        if value is not None and not value.strip():
            raise ValueError(f"{label} filter must not be empty")
    if limit < 1 or max_chars < 1 or per_family_candidates < 1:
        raise ValueError("retrieval limits must be positive")
    families = plan_evidence_families(task)
    candidates: dict[str, list[SearchHit]] = {
        "relevance": brain.query(
            task,
            source=source,
            language=language,
            sector=sector,
            limit=per_family_candidates,
            max_chars=max_chars,
        )
    }
    for family in families:
        candidates[family] = brain.query(
            task,
            source=source,
            language=language,
            sector=sector,
            facet=family,
            limit=per_family_candidates,
            max_chars=max_chars,
        )

    order = ("relevance", *families)
    selected: list[EvidenceHit] = []
    seen: set[tuple[str, str, str]] = set()
    used = 0
    cursor = 0
    while len(selected) < limit:
        progressed = False
        for family in order:
            family_hits = candidates[family]
            if cursor >= len(family_hits):
                continue
            progressed = True
            hit = family_hits[cursor]
            key = (hit.source_uri, hit.relative_path, hit.chunk_hash)
            if key in seen:
                continue
            remaining = max_chars - used
            if remaining <= 0:
                break
            if len(hit.snippet) > remaining:
                if selected:
                    continue
                hit = brain.limit_hit(hit, remaining)
            seen.add(key)
            selected.append(EvidenceHit(family, hit))
            used += len(hit.snippet)
            if len(selected) >= limit:
                break
        if used >= max_chars or not progressed:
            break
        cursor += 1
    return EvidenceBundle(
        policy_version=RETRIEVAL_POLICY_VERSION,
        task=task,
        source=source,
        language=language,
        sector=sector,
        requested_families=families,
        hits=tuple(selected),
        max_chars=max_chars,
        used_chars=used,
    )
