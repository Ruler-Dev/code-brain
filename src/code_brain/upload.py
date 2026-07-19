from __future__ import annotations

import codecs
import hashlib
import os
import shutil
import stat
import tempfile
import unicodedata
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from .ingest import DEFAULT_IGNORED_SUFFIXES, DEFAULT_MAX_FILE_BYTES
from .models import IngestReport

if TYPE_CHECKING:
    from .brain import Brain
    from .config import BrainPaths


UPLOADS_DIRECTORY = ".uploads"
MAX_UPLOAD_FILE_BYTES = 64 * 1024 * 1024
_MAX_SOURCE_NAME_CHARS = 200
_MAX_RELATIVE_PATH_CHARS = 1024
_MAX_PATH_SEGMENT_CHARS = 255
_WINDOWS_INVALID_PATH_CHARS = frozenset('<>:"\\|?*')
_WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{number}" for number in range(1, 10)}
    | {f"LPT{number}" for number in range(1, 10)}
)


def _validate_max_file_bytes(value: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError("max_file_bytes must be an integer")
    if not 1 <= value <= MAX_UPLOAD_FILE_BYTES:
        raise ValueError(f"max_file_bytes must be between 1 and {MAX_UPLOAD_FILE_BYTES} bytes")
    return value


def validate_upload_name(name: str) -> str:
    """Return one normalized logical source name safe on every supported host."""

    if not isinstance(name, str):
        raise TypeError("upload source name must be a string")
    normalized = unicodedata.normalize("NFC", name)
    if not normalized or len(normalized) > _MAX_SOURCE_NAME_CHARS:
        raise ValueError("upload source name must contain 1-200 characters")
    if normalized != normalized.strip():
        raise ValueError("upload source name must not have leading or trailing whitespace")
    if normalized in {".", ".."} or "/" in normalized or "\\" in normalized:
        raise ValueError("upload source name must not contain path syntax")
    if any(unicodedata.category(character).startswith("C") for character in normalized):
        raise ValueError("upload source name must not contain control characters")
    return normalized


def _validate_portable_segment(segment: str) -> None:
    if not segment or segment in {".", ".."}:
        raise ValueError("upload relative path contains an empty or traversal segment")
    if len(segment) > _MAX_PATH_SEGMENT_CHARS:
        raise ValueError("upload relative path contains a segment longer than 255 characters")
    if segment.endswith((" ", ".")):
        raise ValueError("upload relative path segments must not end in a space or dot")
    if any(character in _WINDOWS_INVALID_PATH_CHARS for character in segment):
        raise ValueError("upload relative path contains a non-portable character")
    if any(unicodedata.category(character).startswith("C") for character in segment):
        raise ValueError("upload relative path must not contain control characters")
    device_stem = segment.split(".", maxsplit=1)[0].upper()
    if device_stem in _WINDOWS_RESERVED_NAMES:
        raise ValueError("upload relative path contains a reserved Windows device name")


def validate_upload_relative_path(value: str) -> str:
    """Validate and normalize a source-relative POSIX path for a managed upload."""

    if not isinstance(value, str):
        raise TypeError("upload relative path must be a string")
    normalized = unicodedata.normalize("NFC", value)
    if not normalized or len(normalized) > _MAX_RELATIVE_PATH_CHARS:
        raise ValueError("upload relative path must contain 1-1024 characters")
    if "\\" in normalized or normalized.startswith("/") or normalized.endswith("/"):
        raise ValueError("upload relative path must be a relative POSIX path")
    segments = normalized.split("/")
    for segment in segments:
        _validate_portable_segment(segment)
    relative = PurePosixPath(*segments).as_posix()
    if PurePosixPath(relative).suffix.lower() in DEFAULT_IGNORED_SUFFIXES:
        raise ValueError("upload target has a binary or unsupported suffix")
    return relative


def upload_source_uri(name: str) -> str:
    normalized = validate_upload_name(name)
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    return f"urn:code-brain:upload:{digest}"


def managed_upload_root(paths: BrainPaths, name: str) -> Path:
    normalized = validate_upload_name(name)
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    return paths.sources / UPLOADS_DIRECTORY / f"upload-{digest}"


def _is_link_or_junction(path: Path, path_stat: os.stat_result | None = None) -> bool:
    """Detect POSIX links and Windows reparse points without following them."""

    observed = path_stat if path_stat is not None else path.lstat()
    if stat.S_ISLNK(observed.st_mode):
        return True
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    if reparse_flag and getattr(observed, "st_file_attributes", 0) & reparse_flag:
        return True
    is_junction = getattr(path, "is_junction", None)
    return bool(is_junction is not None and is_junction())


def validate_allowed_upload_file(
    source_path: str | Path,
    allowed_roots: tuple[Path, ...],
) -> Path:
    """Resolve a local MCP input only after rejecting links below its allow-root."""

    lexical = Path(os.path.abspath(Path(source_path).expanduser()))
    matching_root = next((root for root in allowed_roots if lexical.is_relative_to(root)), None)
    if matching_root is None:
        raise PermissionError("path is outside the MCP server's configured allow-roots")
    current = matching_root
    # Build cumulative paths rather than treating nested parts as siblings.
    paths_to_check: list[Path] = [matching_root]
    for part in lexical.relative_to(matching_root).parts:
        current = current / part
        paths_to_check.append(current)
    try:
        for candidate in paths_to_check:
            observed = candidate.lstat()
            if _is_link_or_junction(candidate, observed):
                raise PermissionError("upload path must not traverse a symlink or junction")
    except FileNotFoundError as error:
        raise ValueError(f"upload source does not exist: {lexical}") from error
    resolved = lexical.resolve(strict=True)
    if not resolved.is_relative_to(matching_root):
        raise PermissionError("path is outside the MCP server's configured allow-roots")
    return resolved


def _ensure_private_directory(path: Path) -> None:
    if os.path.lexists(path):
        observed = path.lstat()
        if _is_link_or_junction(path, observed) or not stat.S_ISDIR(observed.st_mode):
            raise ValueError(f"managed upload path is not a plain directory: {path}")
    else:
        path.mkdir(mode=0o700, parents=True)
    if os.name == "posix":
        path.chmod(0o700)


def _copy_utf8_snapshot(source: Path, destination: Path, *, max_file_bytes: int) -> str:
    max_file_bytes = _validate_max_file_bytes(max_file_bytes)
    try:
        source_lstat = source.lstat()
    except FileNotFoundError as error:
        raise ValueError(f"upload source does not exist: {source}") from error
    if _is_link_or_junction(source, source_lstat) or not stat.S_ISREG(source_lstat.st_mode):
        raise ValueError("upload source must be a regular file, not a symlink or junction")
    if source_lstat.st_size > max_file_bytes:
        raise ValueError(f"upload exceeds the {max_file_bytes}-byte file limit")

    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "posix":
        destination.parent.chmod(0o700)
    target_handle, temporary_name = tempfile.mkstemp(prefix=".upload-", dir=destination.parent)
    source_flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    source_handle: int | None = None
    digest = hashlib.sha256()
    decoder = codecs.getincrementaldecoder("utf-8")("strict")
    copied = 0
    try:
        try:
            source_handle = os.open(source, source_flags)
        except OSError as error:
            raise ValueError("upload source could not be opened safely") from error
        opened_before = os.fstat(source_handle)
        if not stat.S_ISREG(opened_before.st_mode) or not os.path.samestat(
            source_lstat, opened_before
        ):
            raise ValueError("upload source changed before it could be copied safely")
        with (
            os.fdopen(source_handle, "rb") as input_stream,
            os.fdopen(target_handle, "wb") as output_stream,
        ):
            source_handle = None
            target_handle = -1
            while block := input_stream.read(1024 * 1024):
                copied += len(block)
                if copied > max_file_bytes:
                    raise ValueError(f"upload exceeds the {max_file_bytes}-byte file limit")
                if b"\0" in block:
                    raise ValueError("upload source is binary data")
                try:
                    decoder.decode(block, final=False)
                except UnicodeDecodeError as error:
                    raise ValueError("upload source is not UTF-8 text") from error
                digest.update(block)
                output_stream.write(block)
            try:
                decoder.decode(b"", final=True)
            except UnicodeDecodeError as error:
                raise ValueError("upload source is not UTF-8 text") from error
            opened_after = os.fstat(input_stream.fileno())
            if (
                opened_after.st_size != opened_before.st_size
                or opened_after.st_mtime_ns != opened_before.st_mtime_ns
            ):
                raise ValueError("upload source changed while it was being copied")
            output_stream.flush()
            os.fsync(output_stream.fileno())
        os.replace(temporary_name, destination)
        if os.name == "posix":
            destination.chmod(0o600)
        return digest.hexdigest()
    finally:
        if source_handle is not None:
            os.close(source_handle)
        if target_handle >= 0:
            os.close(target_handle)
        if os.path.lexists(temporary_name):
            os.unlink(temporary_name)


def validate_managed_upload_source(root: Path, *, expected_name: str | None = None) -> str:
    """Return the sole relative file path after checking a managed upload tree."""

    try:
        root_stat = root.lstat()
    except FileNotFoundError as error:
        raise ValueError(f"managed upload source is missing: {root}") from error
    if _is_link_or_junction(root, root_stat) or not stat.S_ISDIR(root_stat.st_mode):
        raise ValueError("managed upload root must be a plain directory")
    discovered: list[str] = []
    walk_errors: list[OSError] = []
    for directory, directory_names, file_names in os.walk(
        root, followlinks=False, onerror=walk_errors.append
    ):
        base = Path(directory)
        for directory_name in sorted(directory_names):
            candidate = base / directory_name
            observed = candidate.lstat()
            if _is_link_or_junction(candidate, observed) or not stat.S_ISDIR(observed.st_mode):
                raise ValueError("managed upload source contains a symlink or junction")
        for file_name in sorted(file_names):
            candidate = base / file_name
            observed = candidate.lstat()
            if _is_link_or_junction(candidate, observed) or not stat.S_ISREG(observed.st_mode):
                raise ValueError("managed upload source contains a non-regular file")
            relative = candidate.relative_to(root).as_posix()
            discovered.append(validate_upload_relative_path(relative))
    if walk_errors:
        raise OSError(f"managed upload scan encountered {len(walk_errors)} filesystem errors")
    if len(discovered) != 1:
        raise ValueError("a managed upload source must contain exactly one regular file")
    if expected_name is not None and discovered[0] != validate_upload_relative_path(expected_name):
        raise ValueError("managed upload path does not match its expected path")
    return discovered[0]


def _remove_managed_tree(path: Path, *, parent: Path) -> None:
    if path.parent != parent:
        raise ValueError("refusing to remove a path outside the managed upload directory")
    if not os.path.lexists(path):
        return
    observed = path.lstat()
    if _is_link_or_junction(path, observed) or not stat.S_ISDIR(observed.st_mode):
        raise ValueError("refusing to remove a linked or non-directory upload path")
    shutil.rmtree(path)


def ingest_file(
    brain: Brain,
    source_path: str | Path,
    *,
    name: str,
    relative_path: str | None = None,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    overwrite: bool = False,
) -> IngestReport:
    """Copy and index one passive file as a portable, brain-managed source."""

    source = Path(source_path).expanduser()
    source_name = validate_upload_name(name)
    target_relative = validate_upload_relative_path(relative_path or source.name)
    max_file_bytes = _validate_max_file_bytes(max_file_bytes)

    upload_parent = brain.paths.sources / UPLOADS_DIRECTORY
    _ensure_private_directory(upload_parent)
    managed_root = managed_upload_root(brain.paths, source_name)
    expected_uri = upload_source_uri(source_name)
    expected_stored_root = brain.paths.store_source_path(managed_root)
    matching = [item for item in brain.sources() if item["name"] == source_name]
    if matching:
        current = matching[0]
        if (
            current["kind"] != "upload"
            or current["uri"] != expected_uri
            or current["root_path"] != expected_stored_root
        ):
            raise ValueError(f"source name {source_name!r} is already bound to another source")
    has_managed_root = os.path.lexists(managed_root)
    if has_managed_root and not matching:
        raise FileExistsError("managed upload slot exists without matching source metadata")
    if matching and has_managed_root:
        validate_managed_upload_source(managed_root)
    if (matching or has_managed_root) and not overwrite:
        raise FileExistsError(f"upload source {source_name!r} already exists; pass overwrite=True")

    staging_root = Path(tempfile.mkdtemp(prefix=".staging-", dir=upload_parent))
    backup_root: Path | None = None
    try:
        _copy_utf8_snapshot(
            source,
            staging_root.joinpath(*PurePosixPath(target_relative).parts),
            max_file_bytes=max_file_bytes,
        )
        validate_managed_upload_source(staging_root, expected_name=target_relative)
        if has_managed_root:
            backup_root = Path(tempfile.mkdtemp(prefix=".backup-", dir=upload_parent))
            backup_root.rmdir()
            os.replace(managed_root, backup_root)
        os.replace(staging_root, managed_root)
        try:
            report = brain.ingest(
                managed_root,
                name=source_name,
                source_uri=expected_uri,
                kind="upload",
                max_file_bytes=max_file_bytes,
                max_files=1,
                max_total_bytes=max_file_bytes,
            )
        except BaseException:
            restore_error: BaseException | None = None
            try:
                _remove_managed_tree(managed_root, parent=upload_parent)
                if backup_root is not None:
                    os.replace(backup_root, managed_root)
                    backup_root = None
            except BaseException as error:
                restore_error = error
            if restore_error is not None:
                raise RuntimeError(
                    "upload indexing failed and its managed source could not be restored"
                ) from restore_error
            raise
        if backup_root is not None:
            _remove_managed_tree(backup_root, parent=upload_parent)
            backup_root = None
        return report
    finally:
        if (
            backup_root is not None
            and os.path.lexists(backup_root)
            and not os.path.lexists(managed_root)
        ):
            os.replace(backup_root, managed_root)
        if os.path.lexists(staging_root):
            _remove_managed_tree(staging_root, parent=upload_parent)
