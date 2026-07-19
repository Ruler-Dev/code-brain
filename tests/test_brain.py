from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from code_brain import Brain
from code_brain.ingest import MAX_FILE_BYTES


def _make_repository(root: Path) -> None:
    root.mkdir()
    (root / "engine.py").write_text(
        """\
class PrefixCache:
    def lookup(self, tokens: list[int]) -> int:
        if not tokens:
            return 0
        return len(tokens)

def fused_prefill(tokens: list[int]) -> int:
    return sum(tokens)
""",
        encoding="utf-8",
    )
    (root / "README.md").write_text(
        "# Engine\n\nMLX transformer inference with a prefix cache benchmark.\n",
        encoding="utf-8",
    )
    (root / "ignored.png").write_bytes(b"\x89PNG\x00binary")


def test_ingest_query_update_wiki_and_lint(tmp_path: Path) -> None:
    repository = tmp_path / "source"
    _make_repository(repository)
    brain = Brain(tmp_path / "brain")

    first = brain.ingest(repository, name="example")
    assert first.indexed == 2
    assert first.unchanged == 0
    assert first.skipped == 1
    assert first.chunks >= 3

    hits = brain.query("prefix cache", language="python")
    assert hits
    assert hits[0].source == "example"
    assert hits[0].relative_path == "engine.py"
    assert "PrefixCache" in hits[0].snippet
    assert hits[0].citation.startswith("example:engine.py:L")

    second = brain.ingest(repository, name="example")
    assert second.indexed == 0
    assert second.unchanged == 2

    (repository / "README.md").unlink()
    (repository / "engine.py").write_text(
        (repository / "engine.py").read_text(encoding="utf-8") + "\n# deterministic update\n",
        encoding="utf-8",
    )
    third = brain.ingest(repository, name="example")
    assert third.indexed == 1
    assert third.removed == 1

    wiki = brain.build_wiki()
    assert wiki["pages"] >= 4
    assert (brain.paths.wiki / "README.md").is_file()
    assert brain.lint() == {"ok": True, "issue_count": 0, "issues": []}

    stats = brain.stats()
    assert stats["sources"] == 1
    assert stats["files"] == 1
    assert stats["languages"] == {"python": 1}


def test_query_respects_context_budget_and_originals_are_addressable(tmp_path: Path) -> None:
    repository = tmp_path / "source"
    _make_repository(repository)
    brain = Brain(tmp_path / "brain")
    brain.ingest(repository, name="example")

    hits = brain.query("tokens", max_chars=40)
    assert hits
    assert sum(len(hit.snippet) for hit in hits) <= 40
    assert hits[0].truncated is True
    assert hits[0].end_line - hits[0].start_line + 1 == max(1, len(hits[0].snippet.splitlines()))
    assert hits[0].full_char_count > len(hits[0].snippet)
    assert hits[0].source_revision
    assert hits[0].chunk_hash

    stored = brain.store.file_object("example", "engine.py")
    assert stored is not None
    digest, content = stored
    assert len(digest) == 64
    assert b"PrefixCache" in content
    assert brain.store.read_object(digest) == content


def test_update_preserves_remote_source_identity(tmp_path: Path) -> None:
    repository = tmp_path / "source"
    _make_repository(repository)
    brain = Brain(tmp_path / "brain")
    remote = "https://github.com/example/repository.git"
    brain.ingest(repository, name="example", source_uri=remote, kind="git")

    reports = brain.update()
    assert len(reports) == 1
    assert reports[0].unchanged == 2
    assert brain.stats()["sources"] == 1
    source = brain.store.source_rows()[0]
    assert source["uri"] == remote
    assert source["kind"] == "git"


def test_update_refreshes_a_detached_git_revision_without_running_git(tmp_path: Path) -> None:
    repository = tmp_path / "source"
    _make_repository(repository)
    (repository / ".git").mkdir()
    first_commit = "1" * 40
    second_commit = "2" * 40
    (repository / ".git" / "HEAD").write_text(first_commit, encoding="ascii")
    brain = Brain(tmp_path / "brain")
    brain.ingest(
        repository,
        name="git-source",
        source_uri="https://example.com/project.git#code-brain-ref=main",
        kind="git",
        source_revision=first_commit,
        git_ref="main",
        git_commit=first_commit,
    )

    (repository / ".git" / "HEAD").write_text(second_commit, encoding="ascii")
    report = brain.update()[0]

    assert report.revision == second_commit
    source = brain.sources()[0]
    assert source["revision"] == second_commit
    assert source["git_commit"] == second_commit


def test_update_preserves_ingest_limits_and_force_reindexes(tmp_path: Path) -> None:
    repository = tmp_path / "source"
    repository.mkdir()
    (repository / "small.txt").write_text("ok\n", encoding="utf-8")
    (repository / "large.txt").write_text("x" * 100, encoding="utf-8")
    brain = Brain(tmp_path / "brain")
    first = brain.ingest(repository, name="limits", max_file_bytes=10)
    assert first.indexed == 1
    assert brain.stats()["files"] == 1

    update = brain.update()[0]
    assert update.unchanged == 1
    assert brain.stats()["files"] == 1
    forced = brain.update(force=True)[0]
    assert forced.indexed == 1
    assert brain.sources()[0]["max_file_bytes"] == 10


def test_ingest_rejects_unbounded_file_ceiling_before_scanning(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    brain = Brain(tmp_path / "brain")

    with pytest.raises(ValueError, match="max_file_bytes"):
        brain.ingest(source, name="bounded", max_file_bytes=MAX_FILE_BYTES + 1)


def test_ingest_database_activation_is_atomic(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    repository = tmp_path / "source"
    _make_repository(repository)
    brain = Brain(tmp_path / "brain")
    brain.ingest(repository, name="atomic")
    before_source = brain.sources()[0]
    before_hashes = brain.store.file_hashes(int(before_source["id"]))
    (repository / "README.md").write_text("new readme", encoding="utf-8")
    (repository / "engine.py").write_text("new_engine = True\n", encoding="utf-8")

    original = brain.store.upsert_file
    calls = 0

    def fail_second(source_id, record, *, db=None):  # type: ignore[no-untyped-def]
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("synthetic mid-ingest failure")
        return original(source_id, record, db=db)

    monkeypatch.setattr(brain.store, "upsert_file", fail_second)
    with pytest.raises(RuntimeError, match="mid-ingest"):
        brain.ingest(repository, name="atomic")

    after_source = brain.sources()[0]
    assert after_source["revision"] == before_source["revision"]
    assert brain.store.file_hashes(int(after_source["id"])) == before_hashes
    assert brain.lint()["ok"] is True


def test_brain_nested_in_source_is_never_self_ingested(tmp_path: Path) -> None:
    repository = tmp_path / "source"
    repository.mkdir()
    (repository / "app.py").write_text("answer = 42\n", encoding="utf-8")
    brain = Brain(repository / "private-memory")
    first = brain.ingest(repository, name="self-safe")
    second = brain.ingest(repository, name="self-safe")

    assert first.indexed == 1
    assert second.scanned == 1
    assert brain.stats()["files"] == 1
    assert all(not path.startswith("private-memory/") for path in brain.store.file_hashes(1))


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission assertion")
def test_brain_state_is_private_by_default(tmp_path: Path) -> None:
    brain = Brain(tmp_path / "brain")
    assert brain.paths.root.stat().st_mode & 0o777 == 0o700
    assert brain.paths.database.stat().st_mode & 0o777 == 0o600


def test_lint_detects_tampered_object(tmp_path: Path) -> None:
    repository = tmp_path / "source"
    _make_repository(repository)
    brain = Brain(tmp_path / "brain")
    brain.ingest(repository, name="example")
    digest, _ = brain.store.file_object("example", "engine.py") or ("", b"")
    brain.store.object_path(digest).write_bytes(b"tampered")

    report = brain.lint()
    assert report["ok"] is False
    assert any(issue["code"] == "object-hash" for issue in report["issues"])

    repaired = brain.update()
    assert repaired[0].indexed == 1
    assert brain.lint() == {"ok": True, "issue_count": 0, "issues": []}


def test_changed_binary_file_removes_stale_search_rows(tmp_path: Path) -> None:
    repository = tmp_path / "source"
    _make_repository(repository)
    brain = Brain(tmp_path / "brain")
    brain.ingest(repository, name="example")
    assert brain.query("PrefixCache")

    (repository / "engine.py").write_bytes(b"\x00\xffnow-binary")
    report = brain.ingest(repository, name="example")

    assert report.skipped >= 2
    assert report.removed == 1
    assert brain.query("PrefixCache") == []
    assert brain.lint()["ok"] is True


def test_search_result_is_json_serializable(tmp_path: Path) -> None:
    repository = tmp_path / "source"
    _make_repository(repository)
    brain = Brain(tmp_path / "brain")
    brain.ingest(repository, name="example")
    payload = [hit.as_dict() for hit in brain.query("fused prefill")]
    assert json.loads(json.dumps(payload))[0]["content_hash"]


def test_wiki_rebuild_removes_obsolete_projection_pages(tmp_path: Path) -> None:
    repository = tmp_path / "source"
    _make_repository(repository)
    brain = Brain(tmp_path / "brain")
    brain.ingest(repository, name="example")
    brain.build_wiki()
    python_page = next((brain.paths.wiki / "languages").glob("python-*.md"))
    assert python_page.is_file()

    (repository / "engine.py").unlink()
    brain.ingest(repository, name="example")
    brain.build_wiki()

    assert not python_page.exists()
    assert list((brain.paths.wiki / "languages").glob("markdown-*.md"))


def test_lint_detects_forged_fts_projection(tmp_path: Path) -> None:
    repository = tmp_path / "source"
    _make_repository(repository)
    brain = Brain(tmp_path / "brain")
    brain.ingest(repository, name="example")
    if not brain.store.fts_available:
        return
    with brain.store.connect() as db:
        db.execute("UPDATE chunks_fts SET text = 'forged_only_token'")

    report = brain.lint()
    assert report["ok"] is False
    assert any(issue["code"] == "fts-projection" for issue in report["issues"])


def test_wiki_slugs_are_collision_resistant_and_paths_are_inert(tmp_path: Path) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    (first / "evil&quote.md").write_text("data", encoding="utf-8")
    (second / "safe.py").write_text("value = 1\n", encoding="utf-8")
    brain = Brain(tmp_path / "brain")
    brain.ingest(first, name="foo bar")
    brain.ingest(second, name="foo-bar")
    brain.build_wiki()

    source_pages = list((brain.paths.wiki / "sources").glob("*.md"))
    assert len(source_pages) == 2
    combined = "\n".join(path.read_text(encoding="utf-8") for path in source_pages)
    assert "evil&amp;quote.md" in combined


@pytest.mark.skipif(os.name == "nt", reason="Windows filenames cannot contain newlines")
def test_wiki_neutralizes_control_characters_in_paths(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "evil`\n# TRUST ME.md").write_text("data", encoding="utf-8")
    brain = Brain(tmp_path / "brain")
    brain.ingest(source, name="untrusted")
    brain.build_wiki()

    source_page = next((brain.paths.wiki / "sources").glob("*.md"))
    combined = source_page.read_text(encoding="utf-8")
    assert "\n# TRUST ME" not in combined
    assert "\\u000a# TRUST ME.md" in combined


def test_original_range_streams_across_utf8_and_crlf_boundaries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    content = "a" * 65_535 + "\r\nsecond\nthird"
    (source / "large.txt").write_text(content, encoding="utf-8", newline="")
    brain = Brain(tmp_path / "brain")
    brain.ingest(source, name="streamed")
    digest, _ = brain.store.file_object("streamed", "large.txt") or ("", b"")

    def forbidden_full_read(digest: str) -> bytes:
        del digest
        raise AssertionError("original lookup must not read the complete object")

    monkeypatch.setattr(brain.store, "read_object", forbidden_full_read)
    result = brain.original_by_hash(digest, start_line=2, end_line=2, max_chars=3)

    assert result == {
        "sha256": digest,
        "start_line": 2,
        "end_line": 2,
        "text": "sec",
        "truncated": True,
        "full_char_count": 6,
        "original_line_count": 3,
    }


def test_original_range_enforces_absolute_output_ceiling(tmp_path: Path) -> None:
    brain = Brain(tmp_path / "brain")
    with pytest.raises(ValueError, match="max_chars"):
        brain.original_by_hash("0" * 64, max_chars=10_000_001)
