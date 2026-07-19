from __future__ import annotations

from pathlib import Path

import pytest

from code_brain import Brain
from code_brain.retrieval import (
    RETRIEVAL_POLICY_VERSION,
    plan_evidence_families,
    retrieve_evidence_bundle,
)


def test_evidence_family_plan_is_task_conditioned_and_stable() -> None:
    assert plan_evidence_families("fix async cache latency in the API") == (
        "implementation",
        "testing",
        "documentation",
        "performance",
        "error-handling",
        "concurrency",
        "api-design",
    )
    assert plan_evidence_families("improve responsive UI accessibility") == (
        "implementation",
        "testing",
        "documentation",
        "ui-aesthetics",
    )
    assert "ui-aesthetics" not in plan_evidence_families("build package release")


def test_bundle_diversifies_evidence_under_one_hard_context_budget(tmp_path: Path) -> None:
    source = tmp_path / "source"
    (source / "src").mkdir(parents=True)
    (source / "tests").mkdir()
    (source / "src" / "cache.py").write_text(
        "def prefix_cache_lookup(tokens):\n    return len(tokens)\n",
        encoding="utf-8",
    )
    (source / "tests" / "test_cache.py").write_text(
        "def test_prefix_cache_lookup():\n    assert prefix_cache_lookup([]) == 0\n",
        encoding="utf-8",
    )
    (source / "README.md").write_text(
        "# Prefix cache lookup\n\nThe lookup keeps inference latency bounded.\n",
        encoding="utf-8",
    )
    brain = Brain(tmp_path / "brain")
    brain.ingest(source, name="demo")

    bundle = retrieve_evidence_bundle(
        brain,
        "prefix cache lookup",
        language="python",
        limit=6,
        max_chars=500,
    )

    assert bundle.policy_version == RETRIEVAL_POLICY_VERSION
    assert bundle.used_chars <= 500
    assert len(bundle.hits) >= 2
    assert len({item.hit.chunk_hash for item in bundle.hits}) == len(bundle.hits)
    assert {item.family for item in bundle.hits} & {"relevance", "testing"}
    assert all(item.hit.source_revision for item in bundle.hits)
    assert bundle.as_dict()["used_chars"] == bundle.used_chars


def test_bundle_truncates_only_the_first_oversized_hit(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "long.py").write_text(
        "def cache_tokens():\n" + "    cache_tokens = cache_tokens + 1\n" * 50,
        encoding="utf-8",
    )
    brain = Brain(tmp_path / "brain")
    brain.ingest(source, name="demo")

    bundle = retrieve_evidence_bundle(brain, "cache tokens", limit=2, max_chars=17)

    assert bundle.used_chars == 17
    assert len(bundle.hits) == 1
    assert bundle.hits[0].hit.truncated is True


def test_bundle_can_be_confined_to_one_source(tmp_path: Path) -> None:
    brain = Brain(tmp_path / "brain")
    for name in ("trusted", "unrelated"):
        source = tmp_path / name
        source.mkdir()
        (source / "cache.py").write_text(
            f"def prefix_cache():\n    return {name!r}\n",
            encoding="utf-8",
        )
        brain.ingest(source, name=name)

    bundle = brain.evidence_bundle("prefix cache", source="trusted")

    assert bundle.hits
    assert {item.hit.source for item in bundle.hits} == {"trusted"}
    assert bundle.as_dict()["scope"] == {
        "source": "trusted",
        "language": None,
        "sector": None,
    }


def test_bundle_rejects_unbounded_task_text(tmp_path: Path) -> None:
    brain = Brain(tmp_path / "brain")
    with pytest.raises(ValueError, match="character limit"):
        brain.evidence_bundle("x" * 4_097)


def test_empty_source_scope_fails_closed(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "secret.py").write_text("secret_marker = 1\n", encoding="utf-8")
    brain = Brain(tmp_path / "brain")
    brain.ingest(source, name="private")

    with pytest.raises(ValueError, match="source filter"):
        brain.query("secret marker", source="   ")
    with pytest.raises(ValueError, match="source filter"):
        brain.evidence_bundle("secret marker", source="")
    with pytest.raises(ValueError, match="language filter"):
        brain.evidence_bundle("secret marker", source="private", language="")


@pytest.mark.parametrize("limit", [0, -1])
def test_bundle_rejects_invalid_limits(tmp_path: Path, limit: int) -> None:
    brain = Brain(tmp_path / "brain")
    with pytest.raises(ValueError, match="limits"):
        retrieve_evidence_bundle(brain, "task", limit=limit)
