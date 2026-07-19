from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class BrainPaths:
    """All mutable Code-Brain state, rooted below one explicit directory."""

    root: Path

    @classmethod
    def at(cls, root: str | Path) -> BrainPaths:
        return cls(Path(root).expanduser().resolve())

    @property
    def database(self) -> Path:
        return self.root / "brain.sqlite3"

    @property
    def objects(self) -> Path:
        return self.root / "objects"

    @property
    def sources(self) -> Path:
        return self.root / "sources"

    @property
    def wiki(self) -> Path:
        return self.root / "wiki"

    @property
    def work(self) -> Path:
        return self.root / "work"

    def create(self) -> None:
        for path in (self.root, self.objects, self.sources, self.wiki, self.work):
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
            if os.name == "posix":
                path.chmod(0o700)

    def store_source_path(self, path: Path) -> str:
        resolved = path.expanduser().resolve()
        try:
            relative = resolved.relative_to(self.root)
        except ValueError:
            return str(resolved)
        return f"@brain/{relative.as_posix()}"

    def resolve_source_path(self, stored: str) -> Path:
        if not stored.startswith("@brain/"):
            return Path(stored).expanduser().resolve()
        relative = Path(stored.removeprefix("@brain/"))
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("invalid brain-relative source path")
        resolved = (self.root / relative).resolve()
        if not resolved.is_relative_to(self.root):
            raise ValueError("brain-relative source path escapes the brain root")
        return resolved
