from __future__ import annotations

import json
import subprocess
import sys
import zipfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).parents[1]


def _build_wheel(output_directory: Path) -> Path:
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "wheel",
            "--disable-pip-version-check",
            "--no-deps",
            "--wheel-dir",
            str(output_directory),
            str(PROJECT_ROOT),
        ],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    wheels = list(output_directory.glob("code_brain-*.whl"))
    assert len(wheels) == 1
    return wheels[0]


def test_wheel_contains_worker_skill_logo_and_mcp_server(tmp_path: Path) -> None:
    wheel = _build_wheel(tmp_path / "wheel")
    with zipfile.ZipFile(wheel) as archive:
        names = set(archive.namelist())

    assert {
        "code_brain/mcp_server.py",
        "code_brain/resources/code-brain-logo.svg",
        "code_brain/resources/adapters/hermes.config.example.yaml",
        "code_brain/resources/adapters/mio.mcp.example.json",
        "code_brain/resources/adapters/openclaw.config.example.json",
        "code_brain/resources/sandbox/Dockerfile",
        "code_brain/resources/skill/SKILL.md",
        "code_brain/resources/skill/agents/openai.yaml",
        "code_brain/resources/skill/scripts/code_brain.py",
    } <= names


def test_installed_wheel_resolves_bundled_worker_and_skill_without_checkout(
    tmp_path: Path,
) -> None:
    wheel = _build_wheel(tmp_path / "wheel")
    installation = tmp_path / "installed"
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "--no-deps",
            "--target",
            str(installation),
            str(wheel),
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr

    probe = """
import json
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from code_brain.resources import bundled_adapters, bundled_skill, worker_context

skill = bundled_skill()
worker = worker_context()
adapters = bundled_adapters()
print(json.dumps({
    "skill": str(skill),
    "skill_ok": (skill / "SKILL.md").is_file(),
    "worker": str(worker),
    "worker_ok": (worker / "Dockerfile").is_file(),
    "adapters": str(adapters),
    "adapters_ok": (adapters / "mio.mcp.example.json").is_file(),
}))
"""
    inspected = subprocess.run(
        [sys.executable, "-I", "-c", probe, str(installation)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert inspected.returncode == 0, inspected.stderr
    payload = json.loads(inspected.stdout)
    assert payload["skill_ok"] is True
    assert payload["worker_ok"] is True
    assert payload["adapters_ok"] is True
    assert Path(payload["skill"]).is_relative_to(installation)
    assert Path(payload["worker"]).is_relative_to(installation)
    assert Path(payload["adapters"]).is_relative_to(installation)
