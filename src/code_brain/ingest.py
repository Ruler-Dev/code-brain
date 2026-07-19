from __future__ import annotations

import hashlib
import os
import unicodedata
from pathlib import Path

from .chunking import chunk_text
from .languages import (
    classify_facets,
    classify_sector,
    detect_language,
    estimate_complexity,
)
from .models import FileRecord, IngestReport
from .ontology import extract_insights
from .store import INDEX_FORMAT_VERSION, BrainStore

DEFAULT_MAX_FILE_BYTES = 2_000_000
DEFAULT_MAX_FILES = 100_000
DEFAULT_MAX_TOTAL_BYTES = 2_000_000_000
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_FILES = 1_000_000
MAX_TOTAL_BYTES = 64 * 1024 * 1024 * 1024

DEFAULT_IGNORED_DIRECTORIES = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".code-brain",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        ".venv",
        "__pycache__",
        "build",
        "coverage",
        "dist",
        "node_modules",
        "target",
        "vendor",
    }
)

DEFAULT_IGNORED_SUFFIXES = frozenset(
    {
        ".7z",
        ".a",
        ".avi",
        ".bin",
        ".class",
        ".dll",
        ".dylib",
        ".exe",
        ".gif",
        ".gz",
        ".ico",
        ".jar",
        ".jpeg",
        ".jpg",
        ".lockb",
        ".mov",
        ".mp3",
        ".mp4",
        ".o",
        ".otf",
        ".pdf",
        ".png",
        ".pyc",
        ".so",
        ".tar",
        ".ttf",
        ".wav",
        ".webm",
        ".woff",
        ".woff2",
        ".xz",
        ".zip",
    }
)


class RepositoryIngester:
    def __init__(
        self,
        store: BrainStore,
        *,
        max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
        max_files: int = DEFAULT_MAX_FILES,
        max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
    ):
        for label, value, maximum in (
            ("max_file_bytes", max_file_bytes, MAX_FILE_BYTES),
            ("max_files", max_files, MAX_FILES),
            ("max_total_bytes", max_total_bytes, MAX_TOTAL_BYTES),
        ):
            if not isinstance(value, int) or isinstance(value, bool):
                raise TypeError(f"{label} must be an integer")
            if not 1 <= value <= maximum:
                raise ValueError(f"{label} must be between 1 and {maximum}")
        self.store = store
        self.max_file_bytes = max_file_bytes
        self.max_files = max_files
        self.max_total_bytes = max_total_bytes

    def _candidate_paths(self, root: Path) -> tuple[list[Path], int]:
        candidates: list[Path] = []
        skipped = 0
        total_bytes = 0
        walk_errors: list[OSError] = []
        brain_root = self.store.paths.root
        brain_is_nested = brain_root != root and brain_root.is_relative_to(root)
        for directory, directory_names, file_names in os.walk(
            root, followlinks=False, onerror=walk_errors.append
        ):
            directory_names[:] = sorted(
                name
                for name in directory_names
                if name not in DEFAULT_IGNORED_DIRECTORIES
                and not (Path(directory) / name).is_symlink()
                and not (
                    brain_is_nested
                    and (
                        (Path(directory) / name).resolve() == brain_root
                        or brain_root.is_relative_to((Path(directory) / name).resolve())
                    )
                )
            )
            for name in sorted(file_names):
                path = Path(directory) / name
                try:
                    stat = path.lstat()
                except OSError as error:
                    walk_errors.append(error)
                    continue
                if path.is_symlink() or not path.is_file():
                    skipped += 1
                    continue
                if path.suffix.lower() in DEFAULT_IGNORED_SUFFIXES:
                    skipped += 1
                    continue
                if stat.st_size > self.max_file_bytes:
                    skipped += 1
                    continue
                candidates.append(path)
                total_bytes += stat.st_size
                if len(candidates) > self.max_files:
                    raise ValueError(f"source exceeds the {self.max_files}-file limit")
                if total_bytes > self.max_total_bytes:
                    raise ValueError(f"source exceeds the {self.max_total_bytes}-byte scan limit")
        if walk_errors:
            raise OSError(f"source scan encountered {len(walk_errors)} filesystem errors")
        return candidates, skipped

    @staticmethod
    def _validate_source_name(name: str) -> str:
        if not isinstance(name, str):
            raise TypeError("source name must be a string")
        normalized = unicodedata.normalize("NFC", name)
        if not normalized or len(normalized) > 200:
            raise ValueError("source name must contain 1-200 characters")
        if normalized != normalized.strip():
            raise ValueError("source name must not have leading or trailing whitespace")
        if normalized in {".", ".."} or "/" in normalized or "\\" in normalized:
            raise ValueError("source name must not contain path syntax")
        if any(unicodedata.category(character).startswith("C") for character in normalized):
            raise ValueError("source name must not contain control characters")
        return normalized

    @staticmethod
    def _digest_file(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            while block := stream.read(1024 * 1024):
                digest.update(block)
        return digest.hexdigest()

    def ingest_path(
        self,
        source_path: str | Path,
        *,
        name: str | None = None,
        source_uri: str | None = None,
        kind: str = "path",
        source_revision: str | None = None,
        remote_url: str | None = None,
        git_ref: str | None = None,
        git_commit: str | None = None,
        force: bool = False,
    ) -> IngestReport:
        root = Path(source_path).expanduser().resolve()
        if not root.is_dir():
            raise ValueError(f"source is not a directory: {root}")
        candidates, skipped = self._candidate_paths(root)
        manifest: list[tuple[Path, str, str]] = []
        revision_hash = hashlib.sha256()
        for path in candidates:
            relative = path.relative_to(root).as_posix()
            content_hash = self._digest_file(path)
            manifest.append((path, relative, content_hash))
            revision_hash.update(relative.encode())
            revision_hash.update(b"\0")
            revision_hash.update(content_hash.encode())
            revision_hash.update(b"\0")
        manifest_hash = revision_hash.hexdigest()
        revision = source_revision or manifest_hash
        source_name = self._validate_source_name(name or root.name)
        indexed = unchanged = chunks = 0
        observed: set[str] = set()
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            source_id = self.store.upsert_source(
                name=source_name,
                kind=kind,
                uri=source_uri or root.as_uri(),
                root_path=self.store.paths.store_source_path(root),
                revision=revision,
                manifest_hash=manifest_hash,
                max_file_bytes=self.max_file_bytes,
                max_files=self.max_files,
                max_total_bytes=self.max_total_bytes,
                remote_url=remote_url,
                git_ref=git_ref,
                git_commit=git_commit,
                db=db,
            )
            previous = self.store.file_states(source_id, db=db)
            for path, relative, content_hash in manifest:
                prior = previous.get(relative)
                if (
                    not force
                    and prior == (content_hash, INDEX_FORMAT_VERSION)
                    and self.store.object_is_valid(content_hash)
                ):
                    observed.add(relative)
                    unchanged += 1
                    continue
                raw = path.read_bytes()
                if b"\0" in raw[:8192]:
                    skipped += 1
                    continue
                try:
                    content = raw.decode("utf-8")
                except UnicodeDecodeError:
                    skipped += 1
                    continue
                observed.add(relative)
                stored_hash = self.store.put_object(raw)
                if stored_hash != content_hash:
                    raise RuntimeError(f"content changed while ingesting {relative}")
                line_count = len(content.splitlines())
                language = detect_language(path)
                file_chunks = chunk_text(content, language)
                record = FileRecord(
                    path=path,
                    relative_path=relative,
                    language=language,
                    sector=classify_sector(relative, content),
                    complexity=estimate_complexity(content, line_count),
                    facets=classify_facets(relative, content),
                    content=content,
                    content_hash=content_hash,
                    line_count=line_count,
                    insights=extract_insights(relative, language, content),
                    chunks=file_chunks,
                )
                self.store.upsert_file(source_id, record, db=db)
                indexed += 1
                chunks += len(file_chunks)
            removed = self.store.delete_files_not_in(source_id, observed, db=db)
        return IngestReport(
            source_id=source_id,
            source_name=source_name,
            revision=revision,
            scanned=len(manifest),
            indexed=indexed,
            unchanged=unchanged,
            removed=removed,
            skipped=skipped,
            chunks=chunks,
        )
