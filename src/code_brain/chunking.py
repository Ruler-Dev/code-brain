from __future__ import annotations

import ast
import re
from collections.abc import Iterable

from .models import Chunk

MAX_CHUNK_CHARS = 32_000
CHUNK_CHAR_OVERLAP = 2_000

_SYMBOL_PATTERNS: dict[str, re.Pattern[str]] = {
    "javascript": re.compile(
        r"^(?:export\s+)?(?:async\s+)?(?:function|class)\s+([A-Za-z_$][\w$]*)"
    ),
    "typescript": re.compile(
        r"^(?:export\s+)?(?:default\s+)?(?:async\s+)?"
        r"(?:function|class|interface|type|enum)\s+([A-Za-z_$][\w$]*)"
    ),
    "c": re.compile(r"^(?:[\w*]+\s+)+([A-Za-z_]\w*)\s*\([^;]*\)\s*\{"),
    "cpp": re.compile(r"^(?:template\s*<.*>\s*)?(?:[\w:*&<>]+\s+)+([A-Za-z_]\w*)\s*\([^;]*\)"),
    "csharp": re.compile(
        r"^\s*(?:(?:public|private|internal|protected|static|async|sealed|virtual)\s+)*"
        r"(?:class|interface|record|struct|enum|[\w<>,?\[\]]+)\s+([A-Za-z_]\w*)"
    ),
    "go": re.compile(r"^func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)\s*\("),
    "rust": re.compile(r"^(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:fn|struct|enum|trait)\s+(\w+)"),
    "java": re.compile(
        r"^\s*(?:(?:public|private|protected|static|final|abstract)\s+)*"
        r"(?:class|interface|record|enum|[\w<>\[\]]+)\s+([A-Za-z_]\w*)"
    ),
}


def _line_window_chunks(lines: list[str], *, size: int = 120, overlap: int = 15) -> Iterable[Chunk]:
    if not lines:
        return
    step = max(1, size - overlap)
    ordinal = 0
    for start in range(0, len(lines), step):
        end = min(len(lines), start + size)
        text = "\n".join(lines[start:end]).rstrip()
        if text:
            yield Chunk(ordinal, None, "window", start + 1, end, text)
            ordinal += 1
        if end == len(lines):
            break


def _python_symbols(text: str, lines: list[str]) -> list[Chunk]:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return []
    found: list[Chunk] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        start = max(1, node.lineno)
        end = min(len(lines), getattr(node, "end_lineno", node.lineno))
        kind = "class" if isinstance(node, ast.ClassDef) else "function"
        found.append(Chunk(0, node.name, kind, start, end, "\n".join(lines[start - 1 : end])))
    found.sort(key=lambda chunk: (chunk.start_line, chunk.end_line))
    return found


def _generic_symbols(language: str, lines: list[str]) -> list[Chunk]:
    pattern = _SYMBOL_PATTERNS.get(language)
    if pattern is None:
        return []
    starts: list[tuple[int, str]] = []
    for number, line in enumerate(lines, start=1):
        match = pattern.match(line)
        if match:
            starts.append((number, match.group(1)))
    chunks: list[Chunk] = []
    for index, (start, name) in enumerate(starts):
        next_start = starts[index + 1][0] if index + 1 < len(starts) else len(lines) + 1
        end = min(len(lines), max(start, next_start - 1), start + 239)
        chunks.append(Chunk(0, name, "symbol", start, end, "\n".join(lines[start - 1 : end])))
    return chunks


def _bounded_chunk_parts(chunk: Chunk) -> Iterable[Chunk]:
    if len(chunk.text) <= MAX_CHUNK_CHARS:
        yield chunk
        return
    step = MAX_CHUNK_CHARS - CHUNK_CHAR_OVERLAP
    for start in range(0, len(chunk.text), step):
        text = chunk.text[start : start + MAX_CHUNK_CHARS]
        if not text:
            break
        start_line = chunk.start_line + chunk.text.count("\n", 0, start)
        end_line = min(chunk.end_line, start_line + max(0, len(text.splitlines()) - 1))
        yield Chunk(0, chunk.symbol, f"{chunk.kind}-part", start_line, end_line, text)
        if start + MAX_CHUNK_CHARS >= len(chunk.text):
            break


def chunk_text(text: str, language: str) -> tuple[Chunk, ...]:
    """Create structural and bounded fallback chunks without executing source code."""

    lines = text.splitlines()
    structural = (
        _python_symbols(text, lines) if language == "python" else _generic_symbols(language, lines)
    )
    windows = list(_line_window_chunks(lines))
    combined = structural + windows
    seen: set[tuple[int, int, str]] = set()
    result: list[Chunk] = []
    for chunk in combined:
        for bounded in _bounded_chunk_parts(chunk):
            key = (bounded.start_line, bounded.end_line, bounded.text)
            if key in seen:
                continue
            seen.add(key)
            result.append(
                Chunk(
                    ordinal=len(result),
                    symbol=bounded.symbol,
                    kind=bounded.kind,
                    start_line=bounded.start_line,
                    end_line=bounded.end_line,
                    text=bounded.text,
                )
            )
    return tuple(result)
