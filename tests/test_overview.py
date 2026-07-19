from __future__ import annotations

from pathlib import Path

import pytest

from code_brain import Brain
from code_brain.overview import (
    OVERVIEW_FORMAT_VERSION,
    build_repository_overview,
)


def test_repository_overview_binds_architecture_to_source_revision(tmp_path: Path) -> None:
    source = tmp_path / "source"
    (source / "src").mkdir(parents=True)
    (source / "src" / "cache.py").write_text("class Cache:\n    pass\n", encoding="utf-8")
    (source / "src" / "main.py").write_text(
        "from .cache import Cache\nimport json\n",
        encoding="utf-8",
    )
    (source / "tests").mkdir()
    (source / "tests" / "test_cache.py").write_text(
        "from src.cache import Cache\n\ndef test_cache():\n    assert Cache()\n",
        encoding="utf-8",
    )
    (source / "README.md").write_text("# Example\n", encoding="utf-8")
    brain = Brain(tmp_path / "brain")
    report = brain.ingest(source, name="demo")

    overview = build_repository_overview(brain.store, "demo")

    assert overview.version == OVERVIEW_FORMAT_VERSION
    assert overview.revision == report.revision
    assert overview.files == 4
    assert overview.chunks >= 4
    assert overview.artifact_roles == {
        "documentation": 1,
        "source": 2,
        "test": 1,
    }
    assert overview.entrypoints == ("src/main.py",)
    assert overview.internal_edges == 2
    assert overview.unresolved_edges == 1
    assert overview.inbound_hubs[0] == {"path": "src/cache.py", "edges": 2}
    assert overview.external_dependencies == ({"name": "json", "references": 1},)
    payload = overview.as_dict()
    assert payload["source"] == "demo"
    assert payload["internal_edges"] == 2


def test_overview_uses_controlled_persisted_artifact_roles(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "pyproject.toml").write_text(
        "[build-system]\nrequires = ['hatchling']\n",
        encoding="utf-8",
    )
    brain = Brain(tmp_path / "brain")
    brain.ingest(source, name="demo")

    overview = build_repository_overview(brain.store, "demo")

    assert overview.artifact_roles == {"build": 1, "configuration": 1}
    assert "build-deployment" not in overview.artifact_roles


def test_overview_does_not_label_assets_or_docs_as_entrypoints(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "app.css").write_text("body { color: black; }\n", encoding="utf-8")
    (source / "index.md").write_text("# Index\n", encoding="utf-8")
    (source / "main.py").write_text("print('entry')\n", encoding="utf-8")
    (source / "main.dart").write_text("void main() {}\n", encoding="utf-8")
    (source / "main.zig").write_text("pub fn main() void {}\n", encoding="utf-8")
    brain = Brain(tmp_path / "brain")
    brain.ingest(source, name="demo")

    overview = brain.source_overview("demo")

    assert overview.entrypoints == ("main.dart", "main.py", "main.zig")


def test_overview_rejects_unknown_sources(tmp_path: Path) -> None:
    brain = Brain(tmp_path / "brain")
    with pytest.raises(ValueError, match="unknown source"):
        build_repository_overview(brain.store, "missing")
