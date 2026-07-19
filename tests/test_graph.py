from __future__ import annotations

from pathlib import Path

import pytest

from code_brain import Brain
from code_brain.graph import GRAPH_FORMAT_VERSION, build_dependency_graph, extract_dependencies


def test_extracts_dependency_evidence_across_language_families() -> None:
    fixtures = {
        "python": (
            "import os\nfrom .cache import PrefixCache\nfrom . import policy\n",
            {"os", ".cache", ".policy"},
        ),
        "typescript": (
            'import {\n  cache,\n  policy\n} from "./cache";\nconst ui = require("@mio/ui");\n',
            {"./cache", "@mio/ui"},
        ),
        "c": ('#include "cache.h"\n#include <stddef.h>\n', {"cache.h", "stddef.h"}),
        "csharp": ("using Mio.Engine;\n", {"Mio.Engine"}),
        "go": ('import (\n "context"\n "example/cache"\n)\n', {"context", "example/cache"}),
        "rust": ("mod cache;\nuse crate::cache::Prefix;\n", {"cache", "crate::cache::Prefix"}),
        "java": ("import mio.cache.Prefix;\n", {"mio.cache.Prefix"}),
        "swift": ("@testable import MioEngine\n", {"MioEngine"}),
        "shell": ("source ./scripts/common.sh\n", {"./scripts/common.sh"}),
    }

    for language, (text, targets) in fixtures.items():
        edges = extract_dependencies(text, language, f"src/example.{language}")
        assert {edge.target for edge in edges} == targets
        assert all(edge.line >= 1 for edge in edges)


def test_javascript_dependency_lexer_ignores_comments_and_string_literals() -> None:
    edges = extract_dependencies(
        """
// require("comment-only")
const first = 'require("string-only")';
/* import("block-comment-only") */
const second = `import ghost from "template-only"`;
const regex = /require("regex-only")|import("also-regex-only")/gi;
if (ready) {}
/require("line-start-regex-only")/.test(value);
const real = require("real-package");
""",
        "javascript",
        "src/app.js",
    )

    assert [(edge.kind, edge.target) for edge in edges] == [("require", "real-package")]


def test_vue_external_script_and_minified_html_dependencies_are_all_preserved() -> None:
    vue_edges = extract_dependencies(
        '<script src="./logic.js"></script>',
        "vue",
        "src/App.vue",
    )
    html_edges = extract_dependencies(
        '<script src="a.js"></script><script src="b.js"></script>'
        '<link href="a.css"><link href="b.css">',
        "html",
        "index.html",
    )

    assert [(edge.kind, edge.target) for edge in vue_edges] == [("script-src", "./logic.js")]
    assert [(edge.kind, edge.target) for edge in html_edges] == [
        ("link-href", "a.css"),
        ("link-href", "b.css"),
        ("script-src", "a.js"),
        ("script-src", "b.js"),
    ]


def test_build_graph_resolves_local_edges_and_preserves_external_targets(tmp_path: Path) -> None:
    source = tmp_path / "source"
    (source / "src").mkdir(parents=True)
    (source / "src" / "cache.py").write_text("class PrefixCache:\n    pass\n", encoding="utf-8")
    (source / "src" / "main.py").write_text(
        "from .cache import PrefixCache\nimport json\n",
        encoding="utf-8",
    )
    (source / "web").mkdir()
    (source / "web" / "cache.ts").write_text("export const cache = new Map();\n", encoding="utf-8")
    (source / "web" / "app.ts").write_text(
        'import { cache } from "./cache";\nimport React from "react";\n',
        encoding="utf-8",
    )
    brain = Brain(tmp_path / "brain")
    brain.ingest(source, name="demo")

    graph = build_dependency_graph(brain.store)

    assert graph.version == GRAPH_FORMAT_VERSION
    assert graph.source_revisions == {"demo": brain.sources()[0]["revision"]}
    assert graph.nodes == (
        "demo:src/cache.py",
        "demo:src/main.py",
        "demo:web/app.ts",
        "demo:web/cache.ts",
    )
    by_target = {edge.target: edge for edge in graph.edges}
    assert by_target[".cache"].resolved_path == "src/cache.py"
    assert by_target["./cache"].resolved_path == "web/cache.ts"
    assert by_target["json"].resolved_path is None
    assert by_target["react"].resolved_path is None
    assert by_target["react"].source_uri.startswith("file:")
    assert by_target["react"].source_revision
    assert len(by_target["react"].content_hash) == 64
    assert graph.as_dict()["edge_count"] == 4


def test_package_manifest_dependencies_are_graph_evidence() -> None:
    edges = extract_dependencies(
        '{\n  "dependencies": {\n    "react": "latest"\n  },\n'
        '  "devDependencies": {\n    "vitest": "latest"\n  }\n}',
        "json",
        "package.json",
    )
    assert [(edge.line, edge.kind, edge.target) for edge in edges] == [
        (3, "manifest:dependencies", "react"),
        (6, "manifest:devDependencies", "vitest"),
    ]


def test_manifest_line_provenance_uses_top_level_dependency_group() -> None:
    edges = extract_dependencies(
        """{
  "meta": {
    "dependencies": {"wrong": "nested"}
  },
  "dependencies": {
    "real": "1.0"
  }
}
""",
        "json",
        "package.json",
    )

    assert [(edge.line, edge.target) for edge in edges] == [(6, "real")]


def test_manifest_with_duplicate_keys_is_rejected_as_ambiguous() -> None:
    edges = extract_dependencies(
        '{"dependencies":{"old":"1"},"dependencies":{"real":"2"}}',
        "json",
        "package.json",
    )

    assert edges == ()


def test_manifest_filename_detection_is_portable_across_case_semantics() -> None:
    edges = extract_dependencies(
        '{"dependencies":{"react":"1"}}',
        "json",
        "PACKAGE.JSON",
    )

    assert [(edge.kind, edge.target) for edge in edges] == [("manifest:dependencies", "react")]


def test_graph_limits_fail_closed(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "a.py").write_text("import b\n", encoding="utf-8")
    (source / "b.py").write_text("import a\n", encoding="utf-8")
    brain = Brain(tmp_path / "brain")
    brain.ingest(source, name="bounded")

    try:
        build_dependency_graph(brain.store, max_files=1)
    except ValueError as error:
        assert "file limit" in str(error)
    else:
        raise AssertionError("graph file limit was not enforced")

    with pytest.raises(ValueError, match="max_files"):
        brain.dependency_graph(max_files=10**100)


def test_rust_crate_use_resolves_local_module_not_external_dependency(tmp_path: Path) -> None:
    source = tmp_path / "source"
    (source / "src").mkdir(parents=True)
    (source / "src" / "cache.rs").write_text("pub struct Prefix;\n", encoding="utf-8")
    (source / "src" / "main.rs").write_text(
        "mod cache;\nuse crate::cache::Prefix;\n",
        encoding="utf-8",
    )
    brain = Brain(tmp_path / "brain")
    brain.ingest(source, name="rust-demo")

    graph = brain.dependency_graph(source="rust-demo")

    by_target = {edge.target: edge for edge in graph.edges}
    assert by_target["cache"].resolved_path == "src/cache.rs"
    assert by_target["crate::cache::Prefix"].resolved_path == "src/cache.rs"


def test_graph_rejects_unknown_source_and_preserves_empty_source_revision(tmp_path: Path) -> None:
    source = tmp_path / "empty"
    source.mkdir()
    brain = Brain(tmp_path / "brain")
    report = brain.ingest(source, name="empty")

    graph = brain.dependency_graph(source="empty")

    assert graph.nodes == ()
    assert graph.source_revisions == {"empty": report.revision}
    try:
        brain.dependency_graph(source="missing")
    except ValueError as error:
        assert "unknown source" in str(error)
    else:
        raise AssertionError("unknown graph source was accepted")


def test_powershell_local_module_uses_portable_path_resolution(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "Common.psm1").write_text("function Get-Value { 42 }\n", encoding="utf-8")
    (source / "main.ps1").write_text("Import-Module .\\Common.psm1\n", encoding="utf-8")
    brain = Brain(tmp_path / "brain")
    brain.ingest(source, name="powershell-demo")

    graph = brain.dependency_graph(source="powershell-demo")

    edge = next(edge for edge in graph.edges if edge.kind == "import-module")
    assert edge.resolved_path == "Common.psm1"


def test_graph_reports_resource_bound_omissions_instead_of_silent_partial_scan(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "generated.js").write_text(";" * 250_001, encoding="utf-8")
    brain = Brain(tmp_path / "brain")
    brain.ingest(source, name="bounded")

    graph = brain.dependency_graph(source="bounded")
    payload = graph.as_dict()

    assert payload["complete"] is False
    assert payload["edge_count"] == 0
    assert payload["omissions"] == [
        {
            "source": "bounded",
            "source_path": "generated.js",
            "content_hash": graph.omissions[0].content_hash,
            "byte_count": 250_001,
            "reason": "per-file-byte-budget",
        }
    ]


def test_python_absolute_import_resolves_unique_src_layout(tmp_path: Path) -> None:
    source = tmp_path / "source"
    package = source / "src" / "mypkg"
    package.mkdir(parents=True)
    (package / "cache.py").write_text("class Cache:\n    pass\n", encoding="utf-8")
    (package / "main.py").write_text(
        "from mypkg.cache import Cache\n",
        encoding="utf-8",
    )
    brain = Brain(tmp_path / "brain")
    brain.ingest(source, name="python-src")

    graph = brain.dependency_graph(source="python-src")

    assert graph.edges[0].resolved_path == "src/mypkg/cache.py"


def test_python_package_directory_named_lib_is_not_a_second_import_root(tmp_path: Path) -> None:
    source = tmp_path / "source"
    package = source / "src" / "mypkg"
    (package / "lib").mkdir(parents=True)
    (package / "lib" / "utils.py").write_text("VALUE = 1\n", encoding="utf-8")
    (package / "main.py").write_text("import utils\n", encoding="utf-8")
    brain = Brain(tmp_path / "brain")
    brain.ingest(source, name="nested-lib")

    edge = brain.dependency_graph(source="nested-lib").edges[0]

    assert edge.target == "utils"
    assert edge.resolved_path is None


def test_case_mismatch_is_reported_as_candidate_not_exact_resolution(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "Cache.ts").write_text("export const cache = 1;\n", encoding="utf-8")
    (source / "app.ts").write_text('import { cache } from "./cache";\n', encoding="utf-8")
    brain = Brain(tmp_path / "brain")
    brain.ingest(source, name="portable")

    edge = brain.dependency_graph(source="portable").edges[0]

    assert edge.resolved_path is None
    assert edge.resolution_kind == "case-mismatch-candidate"
    assert edge.casefold_candidate == "Cache.ts"


def test_web_root_relative_asset_resolves_public_directory(tmp_path: Path) -> None:
    source = tmp_path / "source"
    (source / "public" / "assets").mkdir(parents=True)
    (source / "public" / "assets" / "app.js").write_text("export {};\n", encoding="utf-8")
    (source / "index.html").write_text('<script src="/assets/app.js"></script>\n', encoding="utf-8")
    brain = Brain(tmp_path / "brain")
    brain.ingest(source, name="web")

    edge = brain.dependency_graph(source="web").edges[0]

    assert edge.resolved_path == "public/assets/app.js"
    assert edge.resolution_kind == "exact"
