from __future__ import annotations

import re
from pathlib import Path

EXTENSIONS: dict[str, str] = {
    ".py": "python",
    ".pyi": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".c": "c",
    ".h": "c",
    ".cc": "cpp",
    ".cpp": "cpp",
    ".cxx": "cpp",
    ".hpp": "cpp",
    ".cs": "csharp",
    ".java": "java",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".go": "go",
    ".rs": "rust",
    ".swift": "swift",
    ".rb": "ruby",
    ".php": "php",
    ".sh": "shell",
    ".bash": "shell",
    ".zsh": "shell",
    ".ps1": "powershell",
    ".sql": "sql",
    ".html": "html",
    ".htm": "html",
    ".css": "css",
    ".scss": "scss",
    ".vue": "vue",
    ".svelte": "svelte",
    ".lua": "lua",
    ".r": "r",
    ".scala": "scala",
    ".ex": "elixir",
    ".exs": "elixir",
    ".erl": "erlang",
    ".fs": "fsharp",
    ".fsx": "fsharp",
    ".dart": "dart",
    ".sol": "solidity",
    ".zig": "zig",
    ".hs": "haskell",
    ".clj": "clojure",
    ".md": "markdown",
    ".rst": "rst",
    ".toml": "toml",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".json": "json",
    ".xml": "xml",
    ".proto": "protobuf",
}

SPECIAL_FILES = {
    "dockerfile": "dockerfile",
    "makefile": "makefile",
    "cmakelists.txt": "cmake",
    "justfile": "just",
}

NON_EXECUTABLE_LANGUAGES = frozenset(
    {
        "cmake",
        "css",
        "dockerfile",
        "html",
        "json",
        "just",
        "makefile",
        "markdown",
        "protobuf",
        "rst",
        "scss",
        "sql",
        "text",
        "toml",
        "xml",
        "yaml",
    }
)
EXECUTABLE_LANGUAGES = frozenset(EXTENSIONS.values()) - NON_EXECUTABLE_LANGUAGES

BRANCH_PATTERN = re.compile(
    r"\b(if|elif|else|for|while|case|catch|except|when|match|switch|&&|\|\|)\b"
)

SECTOR_SIGNALS: dict[str, tuple[str, ...]] = {
    "frontend": ("react", "vue", "svelte", "three.js", "webgl", "css", "tailwind"),
    "game-development": ("unity", "unreal", "godot", "three.js", "shader", "physics"),
    "machine-learning": ("torch", "tensorflow", "mlx", "transformer", "embedding", "model"),
    "data": ("pandas", "spark", "parquet", "warehouse", "etl", "dataframe"),
    "systems": ("kernel", "allocator", "simd", "memory_order", "posix", "win32"),
    "backend": ("fastapi", "django", "flask", "express", "grpc", "controller", "router"),
    "devops": ("docker", "kubernetes", "terraform", "ansible", "github actions", "ci/cd"),
    "mobile": ("swiftui", "uikit", "android", "flutter", "react native"),
    "security": ("cryptography", "authentication", "authorization", "oauth", "tls"),
}


def detect_language(path: Path) -> str:
    if path.name.lower().split(".", maxsplit=1)[0] in {
        "changelog",
        "contributing",
        "readme",
    }:
        return "markdown"
    return SPECIAL_FILES.get(path.name.lower(), EXTENSIONS.get(path.suffix.lower(), "text"))


def estimate_complexity(text: str, line_count: int) -> float:
    branches = len(BRANCH_PATTERN.findall(text))
    return round(1.0 + branches / max(1, line_count) * 10.0, 3)


def classify_sector(path: str, text: str) -> str:
    sample = f"{path}\n{text[:80_000]}".lower()
    scores = {
        sector: sum(sample.count(signal) for signal in signals)
        for sector, signals in SECTOR_SIGNALS.items()
    }
    sector, score = max(scores.items(), key=lambda item: item[1])
    return sector if score else "general-software"


def classify_facets(path: str, text: str) -> tuple[str, ...]:
    sample = f"{path}\n{text[:80_000]}".lower()
    rules = {
        "architecture": ("architecture", "adapter", "facade", "factory", "repository"),
        "testing": ("test_", "describe(", "pytest", "unittest", "assert"),
        "documentation": ("readme", "docs/", "```", "@param"),
        "performance": ("benchmark", "perf", "cache", "vectoriz", "simd", "prefill"),
        "ui-aesthetics": ("design token", "animation", "typography", "theme", "layout"),
        "api-design": ("openapi", "endpoint", "router", "public api", "graphql"),
        "data-modeling": ("schema", "migration", "model", "entity", "dataclass"),
        "concurrency": ("async", "await", "thread", "mutex", "channel", "actor"),
        "error-handling": ("exception", "error", "result<", "try", "catch"),
        "build-tooling": ("pyproject", "package.json", "cmake", "makefile", "cargo.toml"),
        "reverse-engineering": ("disassembl", "decompil", "binary format", "opcode", "abi"),
        "scripting": ("#!/", ".sh", "powershell", "automation"),
    }
    facets = [name for name, signals in rules.items() if any(s in sample for s in signals)]
    return tuple(sorted(facets or ["implementation"]))
