from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from .ontology import insight_errors, insight_from_row
from .store import BrainStore, _lexical_expansion


@dataclass(frozen=True, slots=True)
class LintIssue:
    code: str
    message: str
    path: str | None = None

    def as_dict(self) -> dict[str, str | None]:
        return {"code": self.code, "message": self.message, "path": self.path}


def lint_store(store: BrainStore) -> dict[str, Any]:
    issues: list[LintIssue] = []
    with store.connect() as db:
        foreign_key_issues = db.execute("PRAGMA foreign_key_check").fetchall()
        for row in foreign_key_issues:
            issues.append(LintIssue("foreign-key", f"foreign key violation: {tuple(row)}"))
        if store.fts_available:
            expected_rows = db.execute(
                """
                SELECT c.id, c.text, c.symbol, f.relative_path, f.language,
                       f.sector, f.facets_json
                FROM chunks c JOIN files f ON f.id = c.file_id
                """
            ).fetchall()
            fts_rows = db.execute(
                """
                SELECT chunk_id, text, symbol, relative_path, language, sector, facets
                FROM chunks_fts
                """
            ).fetchall()
            expected = {
                int(row["id"]): (
                    _lexical_expansion(str(row["text"])),
                    str(row["symbol"] or ""),
                    str(row["relative_path"]),
                    str(row["language"]),
                    str(row["sector"]),
                    " ".join(json.loads(row["facets_json"])),
                )
                for row in expected_rows
            }
            observed: dict[int, tuple[str, ...]] = {}
            duplicate_ids: set[int] = set()
            for row in fts_rows:
                chunk_id = int(row["chunk_id"])
                if chunk_id in observed:
                    duplicate_ids.add(chunk_id)
                observed[chunk_id] = (
                    str(row["text"]),
                    str(row["symbol"]),
                    str(row["relative_path"]),
                    str(row["language"]),
                    str(row["sector"]),
                    str(row["facets"]),
                )
            if len(expected_rows) != len(fts_rows):
                issues.append(
                    LintIssue(
                        "fts-count",
                        f"chunks={len(expected_rows)} but chunks_fts={len(fts_rows)}",
                    )
                )
            for chunk_id in sorted(duplicate_ids):
                issues.append(LintIssue("fts-duplicate", f"duplicate FTS chunk {chunk_id}"))
            for chunk_id in sorted(set(expected) | set(observed)):
                if expected.get(chunk_id) != observed.get(chunk_id):
                    issues.append(
                        LintIssue("fts-projection", f"FTS projection mismatch for chunk {chunk_id}")
                    )

    files, chunks = store.integrity_rows()
    for row in files:
        digest = str(row["content_hash"])
        path = str(row["relative_path"])
        try:
            content = store.read_object(digest)
        except OSError:
            issues.append(LintIssue("missing-object", f"missing object {digest}", path))
            continue
        observed = hashlib.sha256(content).hexdigest()
        if observed != digest:
            issues.append(LintIssue("object-hash", f"expected {digest}, observed {observed}", path))
    for row in chunks:
        text = str(row["text"])
        observed = hashlib.sha256(text.encode()).hexdigest()
        expected = str(row["content_hash"])
        path = str(row["relative_path"])
        if observed != expected:
            issues.append(LintIssue("chunk-hash", f"chunk {row['id']} hash mismatch", path))
        start, end, line_count = (
            int(row["start_line"]),
            int(row["end_line"]),
            int(row["line_count"]),
        )
        if start < 1 or end < start or end > max(1, line_count):
            issues.append(
                LintIssue(
                    "chunk-range",
                    f"chunk {row['id']} has invalid lines {start}-{end}/{line_count}",
                    path,
                )
            )
    for row in store.insight_integrity_rows():
        path = str(row["relative_path"])
        try:
            insight = insight_from_row(row)
        except (TypeError, ValueError) as error:
            issues.append(
                LintIssue(
                    "insight-evidence-json",
                    f"insight {row['id']} has invalid evidence: {error}",
                    path,
                )
            )
            continue
        for error in insight_errors(insight, line_count=int(row["line_count"])):
            issues.append(
                LintIssue(
                    f"insight-{error}",
                    f"insight {row['id']} failed ontology validation: {error}",
                    path,
                )
            )
    for row in store.files_missing_current_insights():
        issues.append(
            LintIssue(
                "insight-missing",
                f"current-index file {row['id']} has no ontology insights",
                str(row["relative_path"]),
            )
        )
    return {
        "ok": not issues,
        "issue_count": len(issues),
        "issues": [issue.as_dict() for issue in issues],
    }
