from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from code_brain import Brain
from code_brain.cli import main
from code_brain.upload import (
    MAX_UPLOAD_FILE_BYTES,
    _is_link_or_junction,
    managed_upload_root,
    validate_allowed_upload_file,
    validate_upload_relative_path,
)


def test_ingest_file_copies_one_passive_snapshot_and_updates_portably(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "component.py"
    source.write_text("def render_card():\n    return 'first'\n", encoding="utf-8")
    original_root = tmp_path / "brain-original"
    brain = Brain(original_root)

    def shell_must_not_run(*args, **kwargs):  # type: ignore[no-untyped-def]
        raise AssertionError("single-file ingest must not spawn a process")

    monkeypatch.setattr(subprocess, "Popen", shell_must_not_run)
    report = brain.ingest_file(
        source,
        name="ui-example",
        relative_path="frontend/component.py",
    )

    assert report.indexed == 1
    hit = brain.query("render card")[0]
    assert hit.source == "ui-example"
    assert hit.relative_path == "frontend/component.py"
    assert "first" in hit.snippet
    managed_root = managed_upload_root(brain.paths, "ui-example")
    assert (managed_root / "frontend" / "component.py").read_bytes() == source.read_bytes()
    registered = brain.sources()[0]
    assert registered["kind"] == "upload"
    assert str(registered["root_path"]).startswith("@brain/")
    assert str(registered["uri"]).startswith("urn:code-brain:upload:")

    moved_root = tmp_path / "brain-moved"
    shutil.move(original_root, moved_root)
    moved = Brain(moved_root)
    updated = moved.update()
    assert len(updated) == 1
    assert updated[0].unchanged == 1
    assert moved.query("render card")[0].relative_path == "frontend/component.py"


def test_ingest_file_requires_explicit_overwrite_and_can_change_relative_path(
    tmp_path: Path,
) -> None:
    first = tmp_path / "first.py"
    second = tmp_path / "second.ts"
    first.write_text("old_upload_marker = 1\n", encoding="utf-8")
    second.write_text("export const newUploadMarker = 2;\n", encoding="utf-8")
    brain = Brain(tmp_path / "brain")
    brain.ingest_file(first, name="sample", relative_path="old.py")

    with pytest.raises(FileExistsError, match="overwrite=True"):
        brain.ingest_file(second, name="sample", relative_path="new.ts")
    assert brain.query("old upload marker")
    assert brain.query("new upload marker") == []

    report = brain.ingest_file(
        second,
        name="sample",
        relative_path="src/new.ts",
        overwrite=True,
    )
    assert report.indexed == 1
    assert report.removed == 1
    assert brain.query("old upload marker") == []
    assert brain.query("new upload marker")[0].relative_path == "src/new.ts"
    assert brain.lint()["ok"] is True


def test_ingest_file_never_overwrites_a_non_upload_source(tmp_path: Path) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()
    (repository / "existing.py").write_text("existing_source = True\n", encoding="utf-8")
    candidate = tmp_path / "candidate.py"
    candidate.write_text("candidate_upload = True\n", encoding="utf-8")
    brain = Brain(tmp_path / "brain")
    brain.ingest(repository, name="occupied")

    with pytest.raises(ValueError, match="already bound"):
        brain.ingest_file(candidate, name="occupied", overwrite=True)
    assert brain.sources()[0]["kind"] == "path"
    assert brain.query("existing source")
    assert brain.query("candidate upload") == []


def test_ingest_file_restores_prior_snapshot_when_index_activation_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = tmp_path / "first.py"
    second = tmp_path / "second.py"
    first.write_text("rollback_old_marker = True\n", encoding="utf-8")
    second.write_text("rollback_new_marker = True\n", encoding="utf-8")
    brain = Brain(tmp_path / "brain")
    brain.ingest_file(first, name="rollback", relative_path="source.py")
    managed_file = managed_upload_root(brain.paths, "rollback") / "source.py"
    previous_bytes = managed_file.read_bytes()

    def fail_ingest(*args, **kwargs):  # type: ignore[no-untyped-def]
        raise RuntimeError("synthetic index failure")

    monkeypatch.setattr(brain, "ingest", fail_ingest)
    with pytest.raises(RuntimeError, match="synthetic index failure"):
        brain.ingest_file(
            second,
            name="rollback",
            relative_path="source.py",
            overwrite=True,
        )

    assert managed_file.read_bytes() == previous_bytes
    assert brain.query("rollback old marker")
    assert brain.query("rollback new marker") == []


def test_ingest_file_restores_prior_snapshot_when_directory_swap_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = tmp_path / "first.py"
    second = tmp_path / "second.py"
    first.write_text("swap_old_marker = True\n", encoding="utf-8")
    second.write_text("swap_new_marker = True\n", encoding="utf-8")
    brain = Brain(tmp_path / "brain")
    brain.ingest_file(first, name="swap", relative_path="source.py")
    managed_file = managed_upload_root(brain.paths, "swap") / "source.py"
    previous_bytes = managed_file.read_bytes()
    original_replace = os.replace
    calls = 0

    def fail_staging_activation(source, destination):  # type: ignore[no-untyped-def]
        nonlocal calls
        calls += 1
        if calls == 3:
            raise OSError("synthetic swap failure")
        return original_replace(source, destination)

    monkeypatch.setattr("code_brain.upload.os.replace", fail_staging_activation)
    with pytest.raises(OSError, match="synthetic swap failure"):
        brain.ingest_file(
            second,
            name="swap",
            relative_path="source.py",
            overwrite=True,
        )

    assert managed_file.read_bytes() == previous_bytes
    assert brain.query("swap old marker")
    assert brain.query("swap new marker") == []


@pytest.mark.parametrize(
    "relative_path",
    [
        "../escape.py",
        "/absolute.py",
        "nested\\windows.py",
        "double//segment.py",
        "CON.txt",
        "trailing./file.py",
        "control\nname.py",
        "archive.zip",
    ],
)
def test_upload_relative_paths_are_portable_and_bounded(relative_path: str) -> None:
    with pytest.raises(ValueError):
        validate_upload_relative_path(relative_path)


def test_ingest_file_rejects_oversized_binary_and_link_inputs(tmp_path: Path) -> None:
    brain = Brain(tmp_path / "brain")
    oversized = tmp_path / "large.py"
    oversized.write_bytes(b"x" * 11)
    with pytest.raises(ValueError, match="10-byte"):
        brain.ingest_file(oversized, name="large", max_file_bytes=10)
    with pytest.raises(ValueError, match="must be between"):
        brain.ingest_file(
            oversized,
            name="unbounded",
            max_file_bytes=MAX_UPLOAD_FILE_BYTES + 1,
        )

    binary = tmp_path / "binary.py"
    binary.write_bytes(b"safe-prefix\0binary")
    with pytest.raises(ValueError, match="binary"):
        brain.ingest_file(binary, name="binary")

    target = tmp_path / "target.py"
    target.write_text("linked_marker = True\n", encoding="utf-8")
    link = tmp_path / "link.py"
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("symlinks are unavailable on this runner")
    with pytest.raises(ValueError, match="symlink or junction"):
        brain.ingest_file(link, name="linked")


def test_mcp_allow_root_rejects_symlink_components_and_outside_files(tmp_path: Path) -> None:
    allowed = (tmp_path / "allowed").resolve()
    allowed.mkdir()
    source = allowed / "source.py"
    source.write_text("allowed = True\n", encoding="utf-8")
    assert validate_allowed_upload_file(source, (allowed,)) == source.resolve()

    outside = tmp_path / "outside.py"
    outside.write_text("outside = True\n", encoding="utf-8")
    with pytest.raises(PermissionError, match="outside"):
        validate_allowed_upload_file(outside, (allowed,))

    linked_directory = allowed / "linked"
    try:
        linked_directory.symlink_to(tmp_path, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks are unavailable on this runner")
    with pytest.raises(PermissionError, match="symlink or junction"):
        validate_allowed_upload_file(linked_directory / "outside.py", (allowed,))


def test_windows_reparse_attribute_is_treated_as_a_junction() -> None:
    observed = SimpleNamespace(
        st_mode=stat.S_IFREG,
        st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT,
    )
    assert _is_link_or_junction(Path("unused"), observed) is True  # type: ignore[arg-type]


def test_update_fails_closed_if_managed_upload_contains_a_link(tmp_path: Path) -> None:
    source = tmp_path / "source.py"
    source.write_text("managed_marker = True\n", encoding="utf-8")
    brain = Brain(tmp_path / "brain")
    brain.ingest_file(source, name="managed")
    root = managed_upload_root(brain.paths, "managed")
    extra_link = root / "outside-link.py"
    try:
        extra_link.symlink_to(source)
    except OSError:
        pytest.skip("symlinks are unavailable on this runner")

    with pytest.raises(ValueError, match="non-regular"):
        brain.update()


def test_ingest_file_cli_returns_the_standard_report(tmp_path: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    source = tmp_path / "snippet.js"
    source.write_text("export function uploadedSnippet() { return 1; }\n", encoding="utf-8")
    brain_root = tmp_path / "brain"

    assert (
        main(
            [
                "ingest-file",
                "--brain",
                str(brain_root),
                str(source),
                "--name",
                "cli-upload",
                "--relative-path",
                "examples/snippet.js",
            ]
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    assert report["indexed"] == 1
    stored = Brain(brain_root).store.file_object("cli-upload", "examples/snippet.js")
    assert stored is not None and stored[1] == source.read_bytes()


@pytest.mark.skipif(os.name != "posix", reason="POSIX mode assertion")
def test_managed_upload_files_are_private_by_default(tmp_path: Path) -> None:
    source = tmp_path / "private.py"
    source.write_text("private_marker = True\n", encoding="utf-8")
    brain = Brain(tmp_path / "brain")
    brain.ingest_file(source, name="private")
    managed = managed_upload_root(brain.paths, "private") / "private.py"
    assert managed.stat().st_mode & 0o777 == 0o600
    assert managed.parent.stat().st_mode & 0o777 == 0o700
