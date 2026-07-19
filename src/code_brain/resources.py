from __future__ import annotations

import shutil
import subprocess
from importlib.resources import files
from pathlib import Path

from .sandbox import (
    SandboxJobFailed,
    SandboxUnavailable,
    _container_host_environment,
)


def _repository_resource(relative: str) -> Path | None:
    repository_root = Path(__file__).resolve().parents[2]
    candidate = repository_root / relative
    return candidate if candidate.exists() else None


def worker_context() -> Path:
    checkout = _repository_resource("sandbox")
    if checkout is not None:
        return checkout
    bundled = Path(str(files("code_brain").joinpath("resources", "sandbox")))
    if not (bundled / "Dockerfile").is_file():
        raise FileNotFoundError("bundled worker Dockerfile is missing")
    return bundled


def bundled_skill() -> Path:
    checkout = _repository_resource("skills/code-brain")
    if checkout is not None:
        return checkout
    bundled = Path(str(files("code_brain").joinpath("resources", "skill")))
    if not (bundled / "SKILL.md").is_file():
        raise FileNotFoundError("bundled Code-Brain skill is missing")
    return bundled


def bundled_adapters() -> Path:
    checkout = _repository_resource("adapters")
    if checkout is not None:
        return checkout
    bundled = Path(str(files("code_brain").joinpath("resources", "adapters")))
    if not (bundled / "mio.mcp.example.json").is_file():
        raise FileNotFoundError("bundled harness adapters are missing")
    return bundled


def build_worker_image(*, runtime: str, image: str) -> None:
    executable = shutil.which(runtime)
    if executable is None:
        raise SandboxUnavailable(f"{runtime} is not installed")
    result = subprocess.run(
        [executable, "build", "--tag", image, str(worker_context())],
        env=_container_host_environment(executable),
        check=False,
    )
    if result.returncode:
        raise SandboxJobFailed(f"{runtime} worker image build exited with {result.returncode}")
