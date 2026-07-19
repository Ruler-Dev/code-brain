from __future__ import annotations

from pathlib import Path

from code_brain import Brain
from code_brain.models import InsightRecord
from code_brain.ontology import (
    CONTROLLED_VOCABULARY,
    EXTRACTOR_NAME,
    ONTOLOGY_VERSION,
)

REQUIRED_AXES = {
    "artifact-role",
    "paradigm",
    "interface",
    "technique",
    "quality-signal",
    "failure-mode",
    "evidence-kind",
    "maturity",
    "portability",
    "dependency-role",
    "license-signal",
}


def _make_signal_repository(root: Path) -> None:
    (root / "src").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "src" / "cache_service.py").write_text(
        """\
# SPDX-License-Identifier: MIT
from functools import lru_cache

class CacheService:
    @lru_cache
    async def batched_lookup(self, key: str) -> str:
        # production-ready deterministic retry with max_retries and timeout_seconds
        # Linux Windows macOS POSIX WebAssembly wasm32 Android iOS
        try:
            return await self.streaming_lookup(key)
        except TimeoutError:
            raise

    async def streaming_lookup(self, key: str) -> str:
        return key

@app.get("/cache")
async def cache_route() -> str:
    return "cached"
""",
        encoding="utf-8",
    )
    (root / "tests" / "test_cache.py").write_text(
        """\
from hypothesis import given

@given(value=int)
def test_cache(value: int) -> None:
    assert value == value
""",
        encoding="utf-8",
    )
    (root / "package.json").write_text(
        """\
{
  "dependencies": {"runtime": "1.0.0"},
  "devDependencies": {"dev": "1.0.0"},
  "buildDependencies": {"builder": "1.0.0"},
  "peerDependencies": {"peer": "1.0.0"},
  "optionalDependencies": {"optional": "1.0.0"}
}
""",
        encoding="utf-8",
    )
    (root / "Dockerfile").write_text("FROM python:3.13-slim\n", encoding="utf-8")
    (root / "LICENSE").write_text("MIT License\n\nCopyright (c) 2026 Example\n", encoding="utf-8")


def test_controlled_vocabulary_and_typed_evidence(tmp_path: Path) -> None:
    repository = tmp_path / "source"
    _make_signal_repository(repository)
    brain = Brain(tmp_path / "brain")

    brain.ingest(repository, name="signals")
    vocabulary = brain.insight_vocabulary()
    records = brain.insights()

    assert vocabulary.keys() >= REQUIRED_AXES
    assert records
    assert all(isinstance(record, InsightRecord) for record in records)
    assert {record.axis for record in records} >= REQUIRED_AXES
    assert all("score" not in value for values in vocabulary.values() for value in values)
    for record in records:
        assert record.value in CONTROLLED_VOCABULARY[record.axis]
        assert 0.0 <= record.confidence <= 1.0
        assert record.extractor == EXTRACTOR_NAME
        assert record.version == ONTOLOGY_VERSION
        assert record.evidence
        for evidence in record.evidence:
            assert evidence.signal
            if evidence.origin == "content":
                assert evidence.start_line is not None
                assert evidence.end_line is not None
                assert 1 <= evidence.start_line <= evidence.end_line
            else:
                assert evidence.start_line is None
                assert evidence.end_line is None


def test_insight_filters_and_incremental_replacement(tmp_path: Path) -> None:
    repository = tmp_path / "source"
    repository.mkdir()
    engine = repository / "engine.py"
    engine.write_text("def cached_lookup():\n    return 'cache'\n", encoding="utf-8")
    brain = Brain(tmp_path / "brain")

    brain.ingest(repository, name="incremental")
    cached = brain.insights(
        source="incremental",
        path="engine.py",
        language="python",
        axis="technique",
        value="cache",
        min_confidence=0.5,
    )
    assert len(cached) == 1

    engine.write_text(
        "def events():\n    # streaming async generator\n    yield from ()\n",
        encoding="utf-8",
    )
    brain.ingest(repository, name="incremental")

    assert brain.insights(axis="technique", value="cache") == []
    assert brain.insights(axis="technique", value="streaming")

    engine.unlink()
    brain.ingest(repository, name="incremental")
    assert brain.insights(source="incremental") == []


def test_lint_detects_forged_ontology_record(tmp_path: Path) -> None:
    repository = tmp_path / "source"
    repository.mkdir()
    (repository / "engine.py").write_text("def cache():\n    return None\n", encoding="utf-8")
    brain = Brain(tmp_path / "brain")
    brain.ingest(repository, name="forged")

    with brain.store.connect() as db:
        db.execute(
            "UPDATE insights SET axis = 'fabricated' WHERE id = (SELECT MIN(id) FROM insights)"
        )

    result = brain.lint()
    assert result["ok"] is False
    assert any(issue["code"] == "insight-unknown-axis" for issue in result["issues"])


def test_wiki_contains_controlled_insight_summary(tmp_path: Path) -> None:
    repository = tmp_path / "source"
    _make_signal_repository(repository)
    brain = Brain(tmp_path / "brain")
    brain.ingest(repository, name="wiki-signals")

    report = brain.build_wiki()
    insight_pages = sorted((brain.paths.wiki / "insights").glob("*.md"))
    index = (brain.paths.wiki / "README.md").read_text(encoding="utf-8")
    rendered = "\n".join(page.read_text(encoding="utf-8") for page in insight_pages)

    assert report["pages"] >= len(REQUIRED_AXES) + 1
    assert len(insight_pages) == len(brain.insight_vocabulary())
    assert "## Insights" in index
    assert "<code>cache</code>" in rendered
    assert "observations" in rendered
    assert "quality score" not in rendered.lower()
