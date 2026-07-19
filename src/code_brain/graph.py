from __future__ import annotations

import ast
import json
import posixpath
import re
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .store import BrainStore

GRAPH_FORMAT_VERSION = "dependency-signals-2"
MAX_GRAPH_FILE_BYTES = 250_000
MAX_GRAPH_TOKENS_PER_FILE = 100_000
DEFAULT_MAX_GRAPH_SCAN_BYTES = 20_000_000
MAX_GRAPH_FILES = 100_000
MAX_GRAPH_EDGES = 1_000_000
MAX_GRAPH_SCAN_BYTES = 2_000_000_000

_QUOTED = r"['\"]([^'\"]+)['\"]"
_LINE_PATTERNS: dict[str, tuple[tuple[str, re.Pattern[str]], ...]] = {
    "c": (("include", re.compile(r"^\s*#\s*include\s*[<\"]([^>\"]+)[>\"]")),),
    "cpp": (("include", re.compile(r"^\s*#\s*include\s*[<\"]([^>\"]+)[>\"]")),),
    "csharp": (("using", re.compile(r"^\s*(?:global\s+)?using\s+(?:static\s+)?([\w.]+)\s*;")),),
    "java": (("import", re.compile(r"^\s*import\s+(?:static\s+)?([\w.*]+)\s*;")),),
    "kotlin": (("import", re.compile(r"^\s*import\s+([\w.*]+)")),),
    "swift": (("import", re.compile(r"^\s*(?:@testable\s+)?import\s+([\w.]+)")),),
    "rust": (
        ("use", re.compile(r"^\s*(?:pub\s+)?use\s+([^;]+);")),
        ("module", re.compile(r"^\s*(?:pub\s+)?mod\s+([A-Za-z_]\w*)\s*;")),
        ("extern-crate", re.compile(r"^\s*extern\s+crate\s+([A-Za-z_]\w*)")),
    ),
    "ruby": (("require", re.compile(rf"^\s*require(?:_relative)?\s+{_QUOTED}")),),
    "shell": (("source", re.compile(r"^\s*(?:source|\.)\s+['\"]?([^'\"\s;]+)")),),
    "powershell": (("import-module", re.compile(r"^\s*Import-Module\s+['\"]?([^'\"\s;]+)", re.I)),),
    "css": (("import", re.compile(rf"^\s*@import\s+(?:url\(\s*)?{_QUOTED}")),),
    "scss": (("import", re.compile(rf"^\s*@(import|use|forward)\s+{_QUOTED}")),),
    "html": (
        ("script-src", re.compile(r"<script\b[^>]*\bsrc=['\"]([^'\"]+)['\"]", re.I)),
        ("link-href", re.compile(r"<link\b[^>]*\bhref=['\"]([^'\"]+)['\"]", re.I)),
    ),
}


@dataclass(frozen=True, slots=True)
class DependencyEdge:
    source: str
    source_uri: str
    source_revision: str
    source_path: str
    content_hash: str
    language: str
    kind: str
    target: str
    line: int
    resolved_path: str | None = None
    resolution_kind: str = "unresolved"
    casefold_candidate: str | None = None

    def as_dict(self) -> dict[str, object]:
        return {
            "source": self.source,
            "source_uri": self.source_uri,
            "source_revision": self.source_revision,
            "source_path": self.source_path,
            "content_hash": self.content_hash,
            "language": self.language,
            "kind": self.kind,
            "target": self.target,
            "line": self.line,
            "resolved_path": self.resolved_path,
            "resolution_kind": self.resolution_kind,
            "casefold_candidate": self.casefold_candidate,
        }


@dataclass(frozen=True, slots=True)
class GraphOmission:
    source: str
    source_path: str
    content_hash: str
    byte_count: int
    reason: str

    def as_dict(self) -> dict[str, object]:
        return {
            "source": self.source,
            "source_path": self.source_path,
            "content_hash": self.content_hash,
            "byte_count": self.byte_count,
            "reason": self.reason,
        }


@dataclass(frozen=True, slots=True)
class DependencyGraph:
    version: str
    source_revisions: dict[str, str]
    nodes: tuple[str, ...]
    edges: tuple[DependencyEdge, ...]
    scanned_bytes: int
    omissions: tuple[GraphOmission, ...]

    def as_dict(self) -> dict[str, object]:
        return {
            "version": self.version,
            "source_revisions": self.source_revisions,
            "nodes": list(self.nodes),
            "edges": [edge.as_dict() for edge in self.edges],
            "node_count": len(self.nodes),
            "edge_count": len(self.edges),
            "scanned_bytes": self.scanned_bytes,
            "complete": not self.omissions,
            "omissions": [omission.as_dict() for omission in self.omissions],
        }


@dataclass(frozen=True, slots=True)
class _JSToken:
    kind: str
    value: str
    line: int


class _DependencyTokenBudgetExceeded(ValueError):
    pass


class _DuplicateJSONKey(ValueError):
    pass


def _validate_graph_limits(max_files: int, max_edges: int, max_scan_bytes: int) -> None:
    for label, value, maximum in (
        ("max_files", max_files, MAX_GRAPH_FILES),
        ("max_edges", max_edges, MAX_GRAPH_EDGES),
        ("max_scan_bytes", max_scan_bytes, MAX_GRAPH_SCAN_BYTES),
    ):
        if not isinstance(value, int) or isinstance(value, bool):
            raise TypeError(f"{label} must be an integer")
        if not 1 <= value <= maximum:
            raise ValueError(f"{label} must be between 1 and {maximum}")


def _js_regex_can_start(tokens: list[_JSToken], *, at_line_start: bool) -> bool:
    if not tokens or at_line_start:
        return True
    previous = tokens[-1]
    if previous.kind == "punctuation" and previous.value in "=([{,:;!?&|+-*%^~<>":
        return True
    return previous.kind == "identifier" and previous.value in {
        "await",
        "case",
        "delete",
        "do",
        "else",
        "in",
        "instanceof",
        "of",
        "return",
        "throw",
        "typeof",
        "void",
        "yield",
    }


def _python_dependencies(text: str) -> Iterable[tuple[int, str, str]]:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return ()
    found: list[tuple[int, str, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend((node.lineno, "import", alias.name) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            prefix = "." * node.level
            if node.module:
                found.append((node.lineno, "import-from", f"{prefix}{node.module}"))
            else:
                found.extend(
                    (node.lineno, "import-from", f"{prefix}{alias.name}") for alias in node.names
                )
    return found


def _go_dependencies(lines: list[str]) -> Iterable[tuple[int, str, str]]:
    in_block = False
    for number, line in enumerate(lines, start=1):
        stripped = line.strip()
        if re.match(r"^import\s*\($", stripped):
            in_block = True
            continue
        if in_block and stripped == ")":
            in_block = False
            continue
        if not in_block and not stripped.startswith("import "):
            continue
        match = re.search(_QUOTED, stripped)
        if match:
            yield number, "import", match.group(1)


def _js_tokens(text: str) -> tuple[_JSToken, ...]:
    """Tokenize only what dependency extraction needs, excluding comments/templates."""

    tokens: list[_JSToken] = []
    index = 0
    line = 1
    while index < len(text):
        character = text[index]
        if character.isspace():
            line += character == "\n"
            index += 1
            continue
        if text.startswith("//", index):
            end = text.find("\n", index + 2)
            index = len(text) if end < 0 else end
            continue
        if text.startswith("/*", index):
            end = text.find("*/", index + 2)
            end = len(text) if end < 0 else end + 2
            line += text.count("\n", index, end)
            index = end
            continue
        line_start = text.rfind("\n", 0, index) + 1
        if character == "/" and _js_regex_can_start(
            tokens, at_line_start=not text[line_start:index].strip()
        ):
            index += 1
            escaped = False
            in_character_class = False
            while index < len(text):
                character = text[index]
                if character == "\n":
                    line += 1
                    index += 1
                    break
                if escaped:
                    escaped = False
                elif character == "\\":
                    escaped = True
                elif character == "[":
                    in_character_class = True
                elif character == "]":
                    in_character_class = False
                elif character == "/" and not in_character_class:
                    index += 1
                    while index < len(text) and text[index].isalpha():
                        index += 1
                    break
                index += 1
            continue
        if character in {'"', "'", "`"}:
            quote = character
            start_line = line
            index += 1
            value: list[str] = []
            closed = False
            while index < len(text):
                character = text[index]
                if character == "\\" and index + 1 < len(text):
                    escaped = text[index + 1]
                    line += escaped == "\n"
                    value.append(escaped)
                    index += 2
                    continue
                if character == quote:
                    index += 1
                    closed = True
                    break
                line += character == "\n"
                value.append(character)
                index += 1
            if closed and quote != "`":
                tokens.append(_JSToken("string", "".join(value), start_line))
                if len(tokens) > MAX_GRAPH_TOKENS_PER_FILE:
                    raise _DependencyTokenBudgetExceeded("JavaScript token budget exceeded")
            continue
        if character.isalpha() or character in {"_", "$"}:
            end = index + 1
            while end < len(text) and (text[end].isalnum() or text[end] in {"_", "$"}):
                end += 1
            tokens.append(_JSToken("identifier", text[index:end], line))
            if len(tokens) > MAX_GRAPH_TOKENS_PER_FILE:
                raise _DependencyTokenBudgetExceeded("JavaScript token budget exceeded")
            index = end
            continue
        tokens.append(_JSToken("punctuation", character, line))
        if len(tokens) > MAX_GRAPH_TOKENS_PER_FILE:
            raise _DependencyTokenBudgetExceeded("JavaScript token budget exceeded")
        index += 1
    return tuple(tokens)


def _js_module_dependencies(text: str) -> Iterable[tuple[int, str, str]]:
    tokens = _js_tokens(text)
    found: list[tuple[int, str, str]] = []
    curly_depth = 0
    for index, token in enumerate(tokens):
        if token.value == "{":
            curly_depth += 1
            continue
        if token.value == "}":
            curly_depth = max(0, curly_depth - 1)
            continue
        following = tokens[index + 1 : index + 258]
        if token.kind != "identifier":
            continue
        if (
            token.value in {"import", "require"}
            and len(following) >= 3
            and following[0].value == "("
            and following[1].kind == "string"
            and following[2].value == ")"
            and (index == 0 or tokens[index - 1].value != ".")
        ):
            kind = "dynamic-import" if token.value == "import" else "require"
            found.append((token.line, kind, following[1].value))
            continue
        if curly_depth:
            continue
        if token.value == "import" and following and following[0].kind == "string":
            found.append((token.line, "import", following[0].value))
            continue
        if token.value not in {"import", "export"}:
            continue
        for offset, candidate in enumerate(following):
            if candidate.value == ";":
                break
            if (
                candidate.kind == "identifier"
                and candidate.value == "from"
                and offset + 1 < len(following)
                and following[offset + 1].kind == "string"
            ):
                kind = "import" if token.value == "import" else "export-from"
                found.append((token.line, kind, following[offset + 1].value))
                break
    return found


def _javascript_dependencies(text: str, language: str) -> Iterable[tuple[int, str, str]]:
    if language not in {"vue", "svelte"}:
        return _js_module_dependencies(text)
    found: list[tuple[int, str, str]] = []
    for match in re.finditer(r"<script\b([^>]*)>(.*?)</script\s*>", text, re.I | re.S):
        if language == "vue":
            source = re.search(r"\bsrc\s*=\s*['\"]([^'\"]+)['\"]", match.group(1), re.I)
            if source is not None:
                found.append(
                    (text.count("\n", 0, match.start()) + 1, "script-src", source.group(1))
                )
        line_offset = text.count("\n", 0, match.start(2))
        found.extend(
            (line + line_offset, kind, target)
            for line, kind, target in _js_module_dependencies(match.group(2))
        )
    return found


def _json_object_end(text: str, start: int) -> int | None:
    depth = 0
    in_string = False
    escaped = False
    for position in range(start, len(text)):
        character = text[position]
        if in_string:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                in_string = False
            continue
        if character == '"':
            in_string = True
        elif character == "{":
            depth += 1
        elif character == "}":
            depth -= 1
            if depth == 0:
                return position + 1
    return None


def _top_level_json_object_bounds(text: str) -> dict[str, tuple[int, int]]:
    bounds: dict[str, tuple[int, int]] = {}
    depth = 0
    position = 0
    while position < len(text):
        character = text[position]
        if character == "{":
            depth += 1
            position += 1
            continue
        if character == "}":
            depth -= 1
            position += 1
            continue
        if character != '"':
            position += 1
            continue
        token_start = position
        position += 1
        escaped = False
        while position < len(text):
            character = text[position]
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                position += 1
                break
            position += 1
        if depth != 1:
            continue
        probe = position
        while probe < len(text) and text[probe].isspace():
            probe += 1
        if probe >= len(text) or text[probe] != ":":
            continue
        probe += 1
        while probe < len(text) and text[probe].isspace():
            probe += 1
        if probe >= len(text) or text[probe] != "{":
            continue
        try:
            name = json.loads(text[token_start:position])
        except json.JSONDecodeError:
            continue
        end = _json_object_end(text, probe)
        if isinstance(name, str) and end is not None:
            bounds.setdefault(name, (probe, end))
    return bounds


def _json_object_member_lines(text: str, start: int, end: int) -> dict[str, int]:
    """Map direct JSON object member names to lines in one bounded pass."""

    members: dict[str, int] = {}
    depth = 0
    line = text.count("\n", 0, start) + 1
    position = start
    while position < end:
        character = text[position]
        if character == "\n":
            line += 1
            position += 1
            continue
        if character == "{":
            depth += 1
            position += 1
            continue
        if character == "}":
            depth -= 1
            position += 1
            continue
        if character != '"':
            position += 1
            continue
        token_start = position
        token_line = line
        position += 1
        escaped = False
        while position < end:
            character = text[position]
            if character == "\n":
                line += 1
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                position += 1
                break
            position += 1
        probe = position
        while probe < end and text[probe].isspace():
            probe += 1
        if depth == 1 and probe < end and text[probe] == ":":
            try:
                name = json.loads(text[token_start:position])
            except json.JSONDecodeError:
                continue
            if isinstance(name, str):
                members.setdefault(name, token_line)
    return members


def _manifest_dependencies(
    text: str, path: str, *, limit: int | None = None
) -> Iterable[tuple[int, str, str]]:
    if PurePosixPath(path).name.casefold() not in {"package.json", "composer.json"}:
        return ()

    def reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, item in pairs:
            if key in result:
                raise _DuplicateJSONKey(key)
            result[key] = item
        return result

    try:
        value = json.loads(text, object_pairs_hook=reject_duplicate_keys)
    except (json.JSONDecodeError, UnicodeError, _DuplicateJSONKey):
        return ()
    if not isinstance(value, dict):
        return ()
    groups = (
        "dependencies",
        "devDependencies",
        "peerDependencies",
        "optionalDependencies",
        "require",
        "require-dev",
    )
    found: list[tuple[int, str, str]] = []
    group_bounds = _top_level_json_object_bounds(text)
    for group in groups:
        dependencies = value.get(group)
        if not isinstance(dependencies, dict):
            continue
        bounds = group_bounds.get(group)
        member_lines = _json_object_member_lines(text, *bounds) if bounds is not None else {}
        for name in sorted(dependencies):
            line = member_lines.get(str(name), 1)
            found.append((line, f"manifest:{group}", str(name)))
            if limit is not None and len(found) >= limit:
                return found
    return found


def extract_dependencies(
    text: str,
    language: str,
    path: str,
    *,
    max_dependencies: int | None = None,
) -> tuple[DependencyEdge, ...]:
    """Extract evidence-only dependency signals without executing repository code."""

    if max_dependencies is not None and max_dependencies < 1:
        raise ValueError("dependency extraction limit must be positive")
    lines = text.splitlines()
    raw: list[tuple[int, str, str]] = []
    if language == "python":
        raw.extend(_python_dependencies(text))
    elif language == "go":
        raw.extend(_go_dependencies(lines))
    elif language in {"javascript", "typescript", "vue", "svelte"}:
        raw.extend(_javascript_dependencies(text, language))
    for number, line in enumerate(lines, start=1):
        for kind, pattern in _LINE_PATTERNS.get(language, ()):
            for match in pattern.finditer(line):
                target_group = 2 if language == "scss" else 1
                raw.append((number, kind, match.group(target_group)))
                if max_dependencies is not None and len(raw) >= max_dependencies:
                    break
            if max_dependencies is not None and len(raw) >= max_dependencies:
                break
        if max_dependencies is not None and len(raw) >= max_dependencies:
            break
    raw.extend(_manifest_dependencies(text, path, limit=max_dependencies))
    seen: set[tuple[int, str, str]] = set()
    edges: list[DependencyEdge] = []
    for line, kind, target in sorted(raw):
        normalized = target.strip()
        key = (line, kind, normalized)
        if not normalized or key in seen:
            continue
        seen.add(key)
        edges.append(
            DependencyEdge(
                source="",
                source_uri="",
                source_revision="",
                source_path=path,
                content_hash="",
                language=language,
                kind=kind,
                target=normalized,
                line=line,
            )
        )
        if max_dependencies is not None and len(edges) >= max_dependencies:
            break
    return tuple(edges)


def _safe_posix_join(base: PurePosixPath, target: str) -> str | None:
    normalized = posixpath.normpath(posixpath.join(base.as_posix(), target))
    if normalized == ".." or normalized.startswith("../") or normalized.startswith("/"):
        return None
    return normalized.removeprefix("./")


def _resolution_candidates(edge: DependencyEdge) -> tuple[str, ...]:
    target = edge.target.split("?", maxsplit=1)[0].split("#", maxsplit=1)[0]
    if edge.language == "powershell":
        target = target.replace("\\", "/")
    base = PurePosixPath(edge.source_path).parent
    values: list[str] = []
    if target.startswith("/") and edge.language in {
        "css",
        "html",
        "javascript",
        "scss",
        "svelte",
        "typescript",
        "vue",
    }:
        rooted = target.lstrip("/")
        values.extend((rooted, f"public/{rooted}", f"static/{rooted}"))
    elif edge.language == "python":
        level = len(target) - len(target.lstrip("."))
        module = target.lstrip(".").replace(".", "/")
        parent = base if level else PurePosixPath(".")
        for _ in range(max(0, level - 1)):
            parent = parent.parent
        joined = _safe_posix_join(parent, module)
        if joined:
            values.append(joined)
        if not target.startswith("."):
            values.extend((f"src/{module}", f"lib/{module}"))
    elif (
        target.startswith(".")
        or edge.kind in {"include", "link-href", "script-src", "source"}
        or (edge.language in {"css", "scss"} and edge.kind == "import")
    ):
        joined = _safe_posix_join(base, target)
        if joined:
            values.append(joined)
    elif edge.language in {"java", "kotlin"}:
        values.append(target.removesuffix(".*").replace(".", "/"))
    elif edge.language == "rust" and edge.kind == "use":
        cleaned = target.split(" as ", maxsplit=1)[0].split("::{", maxsplit=1)[0].strip()
        parts = [part for part in cleaned.split("::") if part]
        parent = base
        module_parts: list[str] = []
        if parts and parts[0] == "crate":
            source_parts = PurePosixPath(edge.source_path).parts
            if "src" in source_parts:
                source_index = len(source_parts) - 1 - tuple(reversed(source_parts)).index("src")
                parent = PurePosixPath(*source_parts[: source_index + 1])
            else:
                parent = PurePosixPath(".")
            module_parts = parts[1:]
        elif parts and parts[0] == "self":
            module_parts = parts[1:]
        elif parts and parts[0] == "super":
            while parts and parts[0] == "super":
                parent = parent.parent
                parts.pop(0)
            module_parts = parts
        for length in range(len(module_parts), 0, -1):
            joined = _safe_posix_join(parent, "/".join(module_parts[:length]))
            if joined:
                values.append(joined)
    elif edge.kind == "module" and edge.language == "rust":
        joined = _safe_posix_join(base, target)
        if joined:
            values.append(joined)
    extensions = (
        "",
        ".py",
        ".pyi",
        ".js",
        ".jsx",
        ".ts",
        ".tsx",
        ".c",
        ".h",
        ".cc",
        ".cpp",
        ".hpp",
        ".rs",
        ".go",
        ".java",
        ".kt",
        ".cs",
        ".sh",
        ".css",
        ".scss",
        ".psm1",
        ".psd1",
    )
    candidates: list[str] = []
    for value in values:
        candidates.extend(f"{value}{extension}" for extension in extensions)
        candidates.extend(
            f"{value}/index{extension}" for extension in (".js", ".jsx", ".ts", ".tsx")
        )
        candidates.extend((f"{value}/__init__.py", f"{value}/mod.rs", f"{value}.rs"))
    return tuple(dict.fromkeys(candidates))


def _python_module_index(known_paths: set[str]) -> dict[str, str | None]:
    modules: dict[str, str | None] = {}
    for path in sorted(known_paths):
        parts = PurePosixPath(path).parts
        roots = [index for index, part in enumerate(parts[:-1]) if part in {"src", "lib"}]
        if not roots or not parts[-1].endswith((".py", ".pyi")):
            continue
        relative = list(parts[roots[0] + 1 :])
        filename = relative[-1]
        if filename in {"__init__.py", "__init__.pyi"}:
            relative.pop()
        else:
            relative[-1] = filename.rsplit(".", maxsplit=1)[0]
        if not relative:
            continue
        module = "/".join(relative)
        existing = modules.get(module)
        modules[module] = path if module not in modules else (path if existing == path else None)
    return modules


def _unique_casefold_index(values: Iterable[str]) -> dict[str, str | None]:
    index: dict[str, str | None] = {}
    for value in sorted(values):
        key = value.casefold()
        existing = index.get(key)
        index[key] = value if key not in index else (value if existing == value else None)
    return index


def _resolve_edge(
    edge: DependencyEdge,
    known_paths: set[str],
    python_modules: dict[str, str | None],
    casefold_paths: dict[str, str | None],
    casefold_python_modules: dict[str, str | None],
) -> DependencyEdge:
    candidates = _resolution_candidates(edge)
    resolved = next((path for path in candidates if path in known_paths), None)
    casefold_candidate: str | None = None
    if resolved is None and edge.language == "python" and not edge.target.startswith("."):
        module = edge.target.replace(".", "/")
        resolved = python_modules.get(module)
        if resolved is None:
            casefold_candidate = casefold_python_modules.get(module.casefold())
    if resolved is None and casefold_candidate is None:
        folded_matches = {
            match
            for candidate in candidates
            if (match := casefold_paths.get(candidate.casefold())) is not None
        }
        if len(folded_matches) == 1:
            casefold_candidate = folded_matches.pop()
    return DependencyEdge(
        source=edge.source,
        source_uri=edge.source_uri,
        source_revision=edge.source_revision,
        source_path=edge.source_path,
        content_hash=edge.content_hash,
        language=edge.language,
        kind=edge.kind,
        target=edge.target,
        line=edge.line,
        resolved_path=resolved,
        resolution_kind=(
            "exact"
            if resolved is not None
            else "case-mismatch-candidate"
            if casefold_candidate is not None
            else "unresolved"
        ),
        casefold_candidate=casefold_candidate,
    )


def build_dependency_graph(
    store: BrainStore,
    *,
    source: str | None = None,
    max_files: int = 20_000,
    max_edges: int = 200_000,
    max_scan_bytes: int = DEFAULT_MAX_GRAPH_SCAN_BYTES,
) -> DependencyGraph:
    _validate_graph_limits(max_files, max_edges, max_scan_bytes)
    source_rows, rows = store.architecture_snapshot(source, max_files=max_files)
    if source is not None and not source_rows:
        raise ValueError(f"unknown source: {source}")
    return _build_dependency_graph(
        store,
        source_rows,
        rows,
        max_files=max_files,
        max_edges=max_edges,
        max_scan_bytes=max_scan_bytes,
    )


def _build_dependency_graph(
    store: BrainStore,
    source_rows: Iterable[sqlite3.Row],
    rows: Iterable[sqlite3.Row],
    *,
    max_files: int,
    max_edges: int,
    max_scan_bytes: int,
) -> DependencyGraph:
    rows = list(rows)
    if len(rows) > max_files:
        raise ValueError(f"graph source exceeds the {max_files}-file limit")
    known_by_source: dict[str, set[str]] = {}
    metadata_by_source = {str(item["name"]): item for item in source_rows}
    for row in rows:
        known_by_source.setdefault(str(row["source_name"]), set()).add(str(row["relative_path"]))
    python_modules_by_source = {
        name: _python_module_index(paths) for name, paths in known_by_source.items()
    }
    casefold_paths_by_source = {
        name: _unique_casefold_index(paths) for name, paths in known_by_source.items()
    }
    casefold_python_modules_by_source: dict[str, dict[str, str | None]] = {}
    for source_name, modules in python_modules_by_source.items():
        folded: dict[str, str | None] = {}
        for module, path in sorted(modules.items()):
            if path is None:
                continue
            key = module.casefold()
            existing = folded.get(key)
            folded[key] = path if key not in folded else (path if existing == path else None)
        casefold_python_modules_by_source[source_name] = folded
    edges: list[DependencyEdge] = []
    omissions: list[GraphOmission] = []
    nodes: set[str] = set()
    scanned_bytes = 0
    for row in rows:
        source_name = str(row["source_name"])
        path = str(row["relative_path"])
        nodes.add(f"{source_name}:{path}")
        byte_count = int(row["byte_count"])
        reason: str | None = None
        if byte_count > MAX_GRAPH_FILE_BYTES:
            reason = "per-file-byte-budget"
        elif scanned_bytes + byte_count > max_scan_bytes:
            reason = "global-byte-budget"
        if reason is not None:
            omissions.append(
                GraphOmission(
                    source_name,
                    path,
                    str(row["content_hash"]),
                    byte_count,
                    reason,
                )
            )
            continue
        raw = store.read_object(str(row["content_hash"])).decode("utf-8")
        scanned_bytes += byte_count
        try:
            extracted_edges = extract_dependencies(
                raw,
                str(row["language"]),
                path,
                max_dependencies=max_edges - len(edges) + 1,
            )
        except _DependencyTokenBudgetExceeded:
            omissions.append(
                GraphOmission(
                    source_name,
                    path,
                    str(row["content_hash"]),
                    byte_count,
                    "per-file-token-budget",
                )
            )
            continue
        for extracted in extracted_edges:
            edge = DependencyEdge(
                source=source_name,
                source_uri=str(row["source_uri"]),
                source_revision=str(row["source_revision"]),
                source_path=path,
                content_hash=str(row["content_hash"]),
                language=extracted.language,
                kind=extracted.kind,
                target=extracted.target,
                line=extracted.line,
            )
            edge = _resolve_edge(
                edge,
                known_by_source[source_name],
                python_modules_by_source[source_name],
                casefold_paths_by_source[source_name],
                casefold_python_modules_by_source[source_name],
            )
            edges.append(edge)
            if edge.resolved_path:
                nodes.add(f"{source_name}:{edge.resolved_path}")
            if len(edges) > max_edges:
                raise ValueError(f"graph exceeds the {max_edges}-edge limit")
    edges.sort(key=lambda item: (item.source, item.source_path, item.line, item.kind, item.target))
    revisions = {
        name: str(metadata_by_source[name]["revision"]) for name in sorted(metadata_by_source)
    }
    return DependencyGraph(
        GRAPH_FORMAT_VERSION,
        revisions,
        tuple(sorted(nodes)),
        tuple(edges),
        scanned_bytes,
        tuple(omissions),
    )
