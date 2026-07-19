from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import tempfile
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

from .config import BrainPaths
from .models import FileRecord, InsightRecord, SearchHit
from .ontology import (
    CONTROLLED_VOCABULARY,
    MAX_INSIGHTS_PER_FILE,
    decode_evidence,
    encode_evidence,
    insight_errors,
)

SCHEMA_VERSION = "5"
INDEX_FORMAT_VERSION = "chunks-2:taxonomy-2:ontology-1:fts-2"
_IDENTIFIER = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]{2,}\b")
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def _lexical_expansion(text: str) -> str:
    """Append identifier components so natural-language queries find code symbols."""

    expanded: set[str] = set()
    for match in _IDENTIFIER.finditer(text):
        identifier = match.group(0)
        parts: list[str] = []
        for snake_part in identifier.split("_"):
            parts.extend(_CAMEL_BOUNDARY.split(snake_part))
        normalized = [part.lower() for part in parts if len(part) > 1]
        if len(normalized) > 1:
            expanded.update(normalized)
    if not expanded:
        return text
    return f"{text}\n{' '.join(sorted(expanded))}"


class BrainStore:
    def __init__(self, paths: BrainPaths):
        self.paths = paths
        self.paths.create()
        self._fts_available = True
        self._initialize()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.paths.database)
        if os.name == "posix":
            self.paths.database.chmod(0o600)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
            if os.name == "posix":
                for suffix in ("", "-wal", "-shm"):
                    path = Path(f"{self.paths.database}{suffix}")
                    if path.exists():
                        path.chmod(0o600)

    def _initialize(self) -> None:
        with self.connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            version_row = db.execute(
                "SELECT value FROM meta WHERE key = 'schema_version'"
            ).fetchone()
            if version_row is not None:
                try:
                    observed_version = int(version_row["value"])
                except (TypeError, ValueError) as error:
                    raise RuntimeError("database has an invalid schema version") from error
                if observed_version > int(SCHEMA_VERSION):
                    raise RuntimeError(
                        f"database schema {observed_version} is newer than supported "
                        f"schema {SCHEMA_VERSION}"
                    )
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS sources (
                    id INTEGER PRIMARY KEY,
                    name TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    uri TEXT NOT NULL UNIQUE,
                    root_path TEXT,
                    revision TEXT NOT NULL,
                    manifest_hash TEXT NOT NULL,
                    max_file_bytes INTEGER NOT NULL DEFAULT 2000000,
                    max_files INTEGER NOT NULL DEFAULT 100000,
                    max_total_bytes INTEGER NOT NULL DEFAULT 2000000000,
                    remote_url TEXT,
                    git_ref TEXT,
                    git_commit TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS files (
                    id INTEGER PRIMARY KEY,
                    source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
                    relative_path TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    language TEXT NOT NULL,
                    sector TEXT NOT NULL,
                    complexity REAL NOT NULL,
                    facets_json TEXT NOT NULL,
                    byte_count INTEGER NOT NULL,
                    line_count INTEGER NOT NULL,
                    index_version TEXT NOT NULL,
                    indexed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(source_id, relative_path)
                );
                CREATE TABLE IF NOT EXISTS insights (
                    id INTEGER PRIMARY KEY,
                    file_id INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
                    axis TEXT NOT NULL,
                    value TEXT NOT NULL,
                    confidence REAL NOT NULL CHECK(confidence >= 0.0 AND confidence <= 1.0),
                    evidence_json TEXT NOT NULL,
                    extractor TEXT NOT NULL,
                    version TEXT NOT NULL,
                    UNIQUE(file_id, axis, value, extractor, version)
                );
                CREATE TABLE IF NOT EXISTS chunks (
                    id INTEGER PRIMARY KEY,
                    file_id INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
                    ordinal INTEGER NOT NULL,
                    symbol TEXT,
                    kind TEXT NOT NULL,
                    start_line INTEGER NOT NULL,
                    end_line INTEGER NOT NULL,
                    content_hash TEXT NOT NULL,
                    text TEXT NOT NULL,
                    UNIQUE(file_id, ordinal)
                );
                CREATE INDEX IF NOT EXISTS idx_files_language ON files(language);
                CREATE INDEX IF NOT EXISTS idx_files_sector ON files(sector);
                CREATE INDEX IF NOT EXISTS idx_insights_axis_value
                    ON insights(axis, value);
                CREATE INDEX IF NOT EXISTS idx_insights_file ON insights(file_id);
                CREATE INDEX IF NOT EXISTS idx_chunks_file ON chunks(file_id);
                CREATE UNIQUE INDEX IF NOT EXISTS idx_sources_name ON sources(name);
                """
            )
            self._ensure_column(db, "sources", "manifest_hash", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(db, "sources", "max_file_bytes", "INTEGER NOT NULL DEFAULT 2000000")
            self._ensure_column(db, "sources", "max_files", "INTEGER NOT NULL DEFAULT 100000")
            self._ensure_column(
                db,
                "sources",
                "max_total_bytes",
                "INTEGER NOT NULL DEFAULT 2000000000",
            )
            self._ensure_column(db, "sources", "remote_url", "TEXT")
            self._ensure_column(db, "sources", "git_ref", "TEXT")
            self._ensure_column(db, "sources", "git_commit", "TEXT")
            self._ensure_column(db, "files", "index_version", "TEXT NOT NULL DEFAULT 'legacy'")
            try:
                db.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                        chunk_id UNINDEXED,
                        text,
                        symbol,
                        relative_path,
                        language,
                        sector,
                        facets
                    )
                    """
                )
            except sqlite3.OperationalError:
                self._fts_available = False
            db.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)",
                (SCHEMA_VERSION,),
            )

    @staticmethod
    def _ensure_column(db: sqlite3.Connection, table: str, column: str, declaration: str) -> None:
        columns = {str(row["name"]) for row in db.execute(f"PRAGMA table_info({table})")}
        if column not in columns:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")

    @property
    def fts_available(self) -> bool:
        return self._fts_available

    def put_object(self, content: bytes) -> str:
        digest = hashlib.sha256(content).hexdigest()
        destination = self.object_path(digest)
        if destination.exists() and self.object_is_valid(digest):
            return digest
        destination.parent.mkdir(parents=True, exist_ok=True)
        if os.name == "posix":
            destination.parent.chmod(0o700)
        handle, temporary = tempfile.mkstemp(prefix="object-", dir=destination.parent)
        try:
            with os.fdopen(handle, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, destination)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        return digest

    def object_is_valid(self, digest: str) -> bool:
        try:
            content = self.read_object(digest)
        except OSError:
            return False
        return hashlib.sha256(content).hexdigest() == digest

    def object_path(self, digest: str) -> Path:
        if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
            raise ValueError("invalid SHA-256 object identifier")
        return self.paths.objects / digest[:2] / digest[2:]

    def read_object(self, digest: str) -> bytes:
        return self.object_path(digest).read_bytes()

    def upsert_source(
        self,
        *,
        name: str,
        kind: str,
        uri: str,
        root_path: str | None,
        revision: str,
        manifest_hash: str,
        max_file_bytes: int,
        max_files: int,
        max_total_bytes: int,
        remote_url: str | None = None,
        git_ref: str | None = None,
        git_commit: str | None = None,
        db: sqlite3.Connection | None = None,
    ) -> int:
        if db is None:
            with self.connect() as connection:
                return self.upsert_source(
                    name=name,
                    kind=kind,
                    uri=uri,
                    root_path=root_path,
                    revision=revision,
                    manifest_hash=manifest_hash,
                    max_file_bytes=max_file_bytes,
                    max_files=max_files,
                    max_total_bytes=max_total_bytes,
                    remote_url=remote_url,
                    git_ref=git_ref,
                    git_commit=git_commit,
                    db=connection,
                )
        named = db.execute("SELECT uri FROM sources WHERE name = ?", (name,)).fetchone()
        if named is not None and str(named["uri"]) != uri:
            raise ValueError(f"source name {name!r} is already bound to another URI")
        db.execute(
            """
                INSERT INTO sources(
                    name, kind, uri, root_path, revision, manifest_hash,
                    max_file_bytes, max_files, max_total_bytes,
                    remote_url, git_ref, git_commit
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(uri) DO UPDATE SET
                    name=excluded.name,
                    kind=excluded.kind,
                    root_path=excluded.root_path,
                    revision=excluded.revision,
                    manifest_hash=excluded.manifest_hash,
                    max_file_bytes=excluded.max_file_bytes,
                    max_files=excluded.max_files,
                    max_total_bytes=excluded.max_total_bytes,
                    remote_url=excluded.remote_url,
                    git_ref=excluded.git_ref,
                    git_commit=excluded.git_commit,
                    updated_at=CURRENT_TIMESTAMP
                """,
            (
                name,
                kind,
                uri,
                root_path,
                revision,
                manifest_hash,
                max_file_bytes,
                max_files,
                max_total_bytes,
                remote_url,
                git_ref,
                git_commit,
            ),
        )
        row = db.execute("SELECT id FROM sources WHERE uri = ?", (uri,)).fetchone()
        assert row is not None
        return int(row["id"])

    def file_states(
        self, source_id: int, *, db: sqlite3.Connection | None = None
    ) -> dict[str, tuple[str, str]]:
        if db is None:
            with self.connect() as connection:
                return self.file_states(source_id, db=connection)
        rows = db.execute(
            "SELECT relative_path, content_hash, index_version FROM files WHERE source_id = ?",
            (source_id,),
        ).fetchall()
        return {
            str(row["relative_path"]): (
                str(row["content_hash"]),
                str(row["index_version"]),
            )
            for row in rows
        }

    def file_hashes(
        self, source_id: int, *, db: sqlite3.Connection | None = None
    ) -> dict[str, str]:
        return {path: state[0] for path, state in self.file_states(source_id, db=db).items()}

    def delete_files_not_in(
        self,
        source_id: int,
        relative_paths: set[str],
        *,
        db: sqlite3.Connection | None = None,
    ) -> int:
        if db is None:
            with self.connect() as connection:
                return self.delete_files_not_in(source_id, relative_paths, db=connection)
        existing = self.file_hashes(source_id, db=db)
        stale = sorted(set(existing) - relative_paths)
        if not stale:
            return 0
        for relative_path in stale:
            row = db.execute(
                "SELECT id FROM files WHERE source_id = ? AND relative_path = ?",
                (source_id, relative_path),
            ).fetchone()
            if row is not None:
                self._delete_fts_for_file(db, int(row["id"]))
            db.execute(
                "DELETE FROM files WHERE source_id = ? AND relative_path = ?",
                (source_id, relative_path),
            )
        return len(stale)

    def _delete_fts_for_file(self, db: sqlite3.Connection, file_id: int) -> None:
        if not self._fts_available:
            return
        chunk_ids = [
            int(row["id"])
            for row in db.execute("SELECT id FROM chunks WHERE file_id = ?", (file_id,))
        ]
        db.executemany("DELETE FROM chunks_fts WHERE chunk_id = ?", ((item,) for item in chunk_ids))

    def upsert_file(
        self,
        source_id: int,
        record: FileRecord,
        *,
        db: sqlite3.Connection | None = None,
    ) -> int:
        if db is None:
            with self.connect() as connection:
                return self.upsert_file(source_id, record, db=connection)
        if len(record.insights) > MAX_INSIGHTS_PER_FILE:
            raise ValueError(f"file contains more than {MAX_INSIGHTS_PER_FILE} ontology insights")
        observed_insights: set[tuple[str, str, str, str]] = set()
        for insight in record.insights:
            errors = insight_errors(insight, line_count=record.line_count)
            if errors:
                raise ValueError(
                    f"invalid insight {insight.axis}:{insight.value}: {', '.join(errors)}"
                )
            identity = (
                insight.axis,
                insight.value,
                insight.extractor,
                insight.version,
            )
            if identity in observed_insights:
                raise ValueError(f"duplicate insight {insight.axis}:{insight.value} for one file")
            observed_insights.add(identity)
        facets_json = json.dumps(record.facets, separators=(",", ":"))
        prior = db.execute(
            "SELECT id FROM files WHERE source_id = ? AND relative_path = ?",
            (source_id, record.relative_path),
        ).fetchone()
        if prior is not None:
            self._delete_fts_for_file(db, int(prior["id"]))
        db.execute(
            """
                INSERT INTO files(
                    source_id, relative_path, content_hash, language, sector, complexity,
                    facets_json, byte_count, line_count, index_version
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source_id, relative_path) DO UPDATE SET
                    content_hash=excluded.content_hash,
                    language=excluded.language,
                    sector=excluded.sector,
                    complexity=excluded.complexity,
                    facets_json=excluded.facets_json,
                    byte_count=excluded.byte_count,
                    line_count=excluded.line_count,
                    index_version=excluded.index_version,
                    indexed_at=CURRENT_TIMESTAMP
                """,
            (
                source_id,
                record.relative_path,
                record.content_hash,
                record.language,
                record.sector,
                record.complexity,
                facets_json,
                len(record.content.encode("utf-8")),
                record.line_count,
                INDEX_FORMAT_VERSION,
            ),
        )
        file_row = db.execute(
            "SELECT id FROM files WHERE source_id = ? AND relative_path = ?",
            (source_id, record.relative_path),
        ).fetchone()
        assert file_row is not None
        file_id = int(file_row["id"])
        db.execute("DELETE FROM insights WHERE file_id = ?", (file_id,))
        db.executemany(
            """
            INSERT INTO insights(
                file_id, axis, value, confidence, evidence_json, extractor, version
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                (
                    file_id,
                    insight.axis,
                    insight.value,
                    insight.confidence,
                    encode_evidence(insight.evidence),
                    insight.extractor,
                    insight.version,
                )
                for insight in record.insights
            ),
        )
        db.execute("DELETE FROM chunks WHERE file_id = ?", (file_id,))
        for chunk in record.chunks:
            chunk_hash = hashlib.sha256(chunk.text.encode()).hexdigest()
            cursor = db.execute(
                """
                    INSERT INTO chunks(
                        file_id, ordinal, symbol, kind, start_line, end_line, content_hash, text
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                (
                    file_id,
                    chunk.ordinal,
                    chunk.symbol,
                    chunk.kind,
                    chunk.start_line,
                    chunk.end_line,
                    chunk_hash,
                    chunk.text,
                ),
            )
            if self._fts_available:
                db.execute(
                    """
                        INSERT INTO chunks_fts(
                            chunk_id, text, symbol, relative_path, language, sector, facets
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                    (
                        cursor.lastrowid,
                        _lexical_expansion(chunk.text),
                        chunk.symbol or "",
                        record.relative_path,
                        record.language,
                        record.sector,
                        " ".join(record.facets),
                    ),
                )
        return file_id

    @staticmethod
    def _fts_query(query: str) -> str:
        tokens = [token for token in query.replace('"', " ").split() if token]
        return " AND ".join(f'"{token}"' for token in tokens)

    def search(
        self,
        query: str,
        *,
        source: str | None = None,
        language: str | None = None,
        sector: str | None = None,
        facet: str | None = None,
        limit: int = 8,
    ) -> list[SearchHit]:
        if not query.strip():
            raise ValueError("query must not be empty")
        limit = max(1, min(limit, 100))
        filters: list[str] = []
        parameters: list[object] = []
        if source is not None:
            filters.append("s.name = ?")
            parameters.append(source)
        if language is not None:
            filters.append("f.language = ?")
            parameters.append(language)
        if sector is not None:
            filters.append("f.sector = ?")
            parameters.append(sector)
        if facet is not None:
            filters.append("f.facets_json LIKE ?")
            parameters.append(f'%"{facet}"%')
        where = " AND " + " AND ".join(filters) if filters else ""

        with self.connect() as db:
            if self._fts_available:
                expression = self._fts_query(query)
                if not expression:
                    raise ValueError("query contains no searchable tokens")
                rows = db.execute(
                    f"""
                    SELECT c.id AS chunk_id, s.name AS source, s.uri AS source_uri,
                           s.revision AS source_revision, f.relative_path, f.language,
                           f.sector, f.complexity, c.symbol, c.kind, c.start_line,
                           c.end_line, c.text, f.content_hash,
                           c.content_hash AS chunk_hash, f.facets_json,
                           -bm25(chunks_fts) AS score
                    FROM chunks_fts
                    JOIN chunks c ON c.id = chunks_fts.chunk_id
                    JOIN files f ON f.id = c.file_id
                    JOIN sources s ON s.id = f.source_id
                    WHERE chunks_fts MATCH ? {where}
                    ORDER BY bm25(chunks_fts), s.name, f.relative_path,
                             c.start_line, f.content_hash, c.id
                    LIMIT ?
                    """,
                    (expression, *parameters, limit),
                ).fetchall()
            else:
                like = f"%{query}%"
                rows = db.execute(
                    f"""
                    SELECT c.id AS chunk_id, s.name AS source, s.uri AS source_uri,
                           s.revision AS source_revision, f.relative_path, f.language,
                           f.sector, f.complexity, c.symbol, c.kind, c.start_line,
                           c.end_line, c.text, f.content_hash,
                           c.content_hash AS chunk_hash, f.facets_json, 0.0 AS score
                    FROM chunks c
                    JOIN files f ON f.id = c.file_id
                    JOIN sources s ON s.id = f.source_id
                    WHERE (c.text LIKE ? OR c.symbol LIKE ?) {where}
                    ORDER BY s.name, f.relative_path, c.start_line,
                             f.content_hash, c.id
                    LIMIT ?
                    """,
                    (like, like, *parameters, limit),
                ).fetchall()
        return [
            SearchHit(
                chunk_id=int(row["chunk_id"]),
                source=str(row["source"]),
                source_uri=str(row["source_uri"]),
                source_revision=str(row["source_revision"]),
                relative_path=str(row["relative_path"]),
                language=str(row["language"]),
                sector=str(row["sector"]),
                complexity=float(row["complexity"]),
                symbol=str(row["symbol"]) if row["symbol"] else None,
                kind=str(row["kind"]),
                start_line=int(row["start_line"]),
                end_line=int(row["end_line"]),
                score=float(row["score"]),
                snippet=str(row["text"]),
                content_hash=str(row["content_hash"]),
                chunk_hash=str(row["chunk_hash"]),
                facets=tuple(json.loads(row["facets_json"])),
                truncated=False,
                full_char_count=len(str(row["text"])),
            )
            for row in rows
        ]

    def chunk_by_id(self, chunk_id: int) -> SearchHit | None:
        with self.connect() as db:
            row = db.execute(
                """
                SELECT c.id AS chunk_id, s.name AS source, s.uri AS source_uri,
                       s.revision AS source_revision, f.relative_path, f.language,
                       f.sector, f.complexity, c.symbol, c.kind, c.start_line,
                       c.end_line, c.text, f.content_hash,
                       c.content_hash AS chunk_hash, f.facets_json, 0.0 AS score
                FROM chunks c
                JOIN files f ON f.id = c.file_id
                JOIN sources s ON s.id = f.source_id
                WHERE c.id = ?
                """,
                (chunk_id,),
            ).fetchone()
        if row is None:
            return None
        return SearchHit(
            chunk_id=int(row["chunk_id"]),
            source=str(row["source"]),
            source_uri=str(row["source_uri"]),
            source_revision=str(row["source_revision"]),
            relative_path=str(row["relative_path"]),
            language=str(row["language"]),
            sector=str(row["sector"]),
            complexity=float(row["complexity"]),
            symbol=str(row["symbol"]) if row["symbol"] else None,
            kind=str(row["kind"]),
            start_line=int(row["start_line"]),
            end_line=int(row["end_line"]),
            score=0.0,
            snippet=str(row["text"]),
            content_hash=str(row["content_hash"]),
            chunk_hash=str(row["chunk_hash"]),
            facets=tuple(json.loads(row["facets_json"])),
            truncated=False,
            full_char_count=len(str(row["text"])),
        )

    def insights(
        self,
        *,
        source: str | None = None,
        relative_path: str | None = None,
        language: str | None = None,
        axis: str | None = None,
        value: str | None = None,
        min_confidence: float = 0.0,
        limit: int = 1_000,
    ) -> list[InsightRecord]:
        """List persisted, evidence-backed observations with exact-match filters."""

        if not 0.0 <= min_confidence <= 1.0:
            raise ValueError("min_confidence must be between 0 and 1")
        if limit < 1:
            raise ValueError("limit must be positive")
        if axis is not None and axis not in CONTROLLED_VOCABULARY:
            raise ValueError(f"unknown insight axis: {axis}")
        if axis is not None and value is not None and value not in CONTROLLED_VOCABULARY[axis]:
            raise ValueError(f"unknown insight value for {axis}: {value}")

        filters = ["i.confidence >= ?"]
        parameters: list[object] = [min_confidence]
        for column, candidate in (
            ("s.name", source),
            ("f.relative_path", relative_path),
            ("f.language", language),
            ("i.axis", axis),
            ("i.value", value),
        ):
            if candidate is not None:
                filters.append(f"{column} = ?")
                parameters.append(candidate)
        where = " AND ".join(filters)
        with self.connect() as db:
            rows = db.execute(
                f"""
                SELECT i.id AS insight_id, i.file_id, s.name AS source,
                       s.uri AS source_uri, s.revision AS source_revision,
                       f.relative_path, f.language, i.axis, i.value,
                       i.confidence, i.evidence_json, i.extractor, i.version
                FROM insights i
                JOIN files f ON f.id = i.file_id
                JOIN sources s ON s.id = f.source_id
                WHERE {where}
                ORDER BY s.name, f.relative_path, i.axis, i.value,
                         i.confidence DESC, i.id
                LIMIT ?
                """,
                (*parameters, min(limit, 10_000)),
            ).fetchall()
        return [
            InsightRecord(
                insight_id=int(row["insight_id"]),
                file_id=int(row["file_id"]),
                source=str(row["source"]),
                source_uri=str(row["source_uri"]),
                source_revision=str(row["source_revision"]),
                relative_path=str(row["relative_path"]),
                language=str(row["language"]),
                axis=str(row["axis"]),
                value=str(row["value"]),
                confidence=float(row["confidence"]),
                evidence=decode_evidence(str(row["evidence_json"])),
                extractor=str(row["extractor"]),
                version=str(row["version"]),
            )
            for row in rows
        ]

    def file_object(self, source: str, relative_path: str) -> tuple[str, bytes] | None:
        with self.connect() as db:
            row = db.execute(
                """
                SELECT f.content_hash FROM files f
                JOIN sources s ON s.id = f.source_id
                WHERE s.name = ? AND f.relative_path = ?
                """,
                (source, relative_path),
            ).fetchone()
        if row is None:
            return None
        digest = str(row["content_hash"])
        return digest, self.read_object(digest)

    def stats(self) -> dict[str, object]:
        with self.connect() as db:
            counts = {
                table: int(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
                for table in ("sources", "files", "chunks", "insights")
            }
            languages = {
                str(row["language"]): int(row["count"])
                for row in db.execute(
                    "SELECT language, COUNT(*) AS count FROM files GROUP BY language"
                )
            }
            sectors = {
                str(row["sector"]): int(row["count"])
                for row in db.execute("SELECT sector, COUNT(*) AS count FROM files GROUP BY sector")
            }
            insight_axes = {
                str(row["axis"]): int(row["count"])
                for row in db.execute(
                    "SELECT axis, COUNT(*) AS count FROM insights GROUP BY axis ORDER BY axis"
                )
            }
        return {
            **counts,
            "languages": languages,
            "sectors": sectors,
            "insight_axes": insight_axes,
            "fts5": self._fts_available,
            "schema_version": SCHEMA_VERSION,
            "index_version": INDEX_FORMAT_VERSION,
        }

    def source_rows(self) -> Sequence[sqlite3.Row]:
        with self.connect() as db:
            return db.execute("SELECT * FROM sources ORDER BY name").fetchall()

    def sources(self) -> list[dict[str, object]]:
        return [
            {
                "id": int(row["id"]),
                "name": str(row["name"]),
                "kind": str(row["kind"]),
                "uri": str(row["uri"]),
                "root_path": str(row["root_path"]) if row["root_path"] else None,
                "revision": str(row["revision"]),
                "manifest_hash": str(row["manifest_hash"]),
                "remote_url": str(row["remote_url"]) if row["remote_url"] else None,
                "git_ref": str(row["git_ref"]) if row["git_ref"] else None,
                "git_commit": str(row["git_commit"]) if row["git_commit"] else None,
                "max_file_bytes": int(row["max_file_bytes"]),
                "max_files": int(row["max_files"]),
                "max_total_bytes": int(row["max_total_bytes"]),
                "created_at": str(row["created_at"]),
                "updated_at": str(row["updated_at"]),
            }
            for row in self.source_rows()
        ]

    def file_rows(self) -> Sequence[sqlite3.Row]:
        with self.connect() as db:
            return db.execute(
                """
                SELECT f.*, s.name AS source_name FROM files f
                JOIN sources s ON s.id = f.source_id
                ORDER BY s.name, f.relative_path
                """
            ).fetchall()

    def architecture_snapshot(
        self, source: str | None = None, *, max_files: int | None = None
    ) -> tuple[Sequence[sqlite3.Row], Sequence[sqlite3.Row]]:
        """Return source metadata and files from one explicit SQLite read snapshot."""

        if max_files is not None and not 1 <= max_files <= 100_000:
            raise ValueError("architecture snapshot file limit must be between 1 and 100000")
        source_filter = "WHERE name = ?" if source is not None else ""
        file_filter = "WHERE s.name = ?" if source is not None else ""
        parameters: tuple[object, ...] = (source,) if source is not None else ()
        limit_clause = "LIMIT ?" if max_files is not None else ""
        file_parameters = (*parameters, max_files + 1) if max_files is not None else parameters
        with self.connect() as db:
            db.execute("BEGIN")
            sources = db.execute(
                f"SELECT * FROM sources {source_filter} ORDER BY name",
                parameters,
            ).fetchall()
            files = db.execute(
                f"""
                SELECT f.*, s.name AS source_name, s.uri AS source_uri,
                       s.revision AS source_revision,
                       (SELECT COUNT(*) FROM chunks c WHERE c.file_id = f.id) AS chunk_count,
                       (SELECT GROUP_CONCAT(i.value, char(31)) FROM insights i
                        WHERE i.file_id = f.id AND i.axis = 'artifact-role')
                           AS artifact_roles
                FROM files f JOIN sources s ON s.id = f.source_id
                {file_filter}
                ORDER BY s.name, f.relative_path
                {limit_clause}
                """,
                file_parameters,
            ).fetchall()
        return sources, files

    def integrity_rows(self) -> tuple[list[sqlite3.Row], list[sqlite3.Row]]:
        with self.connect() as db:
            files = db.execute("SELECT id, relative_path, content_hash FROM files").fetchall()
            chunks = db.execute(
                """
                SELECT c.id, c.start_line, c.end_line, c.content_hash, c.text,
                       f.line_count, f.relative_path
                FROM chunks c JOIN files f ON f.id = c.file_id
                """
            ).fetchall()
        return files, chunks

    def insight_integrity_rows(self) -> Sequence[sqlite3.Row]:
        with self.connect() as db:
            return db.execute(
                """
                SELECT i.*, f.relative_path, f.line_count, f.index_version
                FROM insights i JOIN files f ON f.id = i.file_id
                ORDER BY f.relative_path, i.axis, i.value
                """
            ).fetchall()

    def files_missing_current_insights(self) -> Sequence[sqlite3.Row]:
        with self.connect() as db:
            return db.execute(
                """
                SELECT f.id, f.relative_path
                FROM files f
                WHERE f.index_version = ?
                  AND NOT EXISTS (
                      SELECT 1 FROM insights i WHERE i.file_id = f.id
                  )
                ORDER BY f.relative_path
                """,
                (INDEX_FORMAT_VERSION,),
            ).fetchall()

    def insight_summary_rows(self) -> Sequence[sqlite3.Row]:
        with self.connect() as db:
            return db.execute(
                """
                SELECT axis, value, COUNT(*) AS count,
                       AVG(confidence) AS average_confidence
                FROM insights
                GROUP BY axis, value
                ORDER BY axis, value
                """
            ).fetchall()
