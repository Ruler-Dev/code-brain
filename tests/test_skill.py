from __future__ import annotations

from pathlib import Path

from code_brain.resources import bundled_skill, worker_context


def test_bundled_skill_is_complete_and_portable() -> None:
    root = Path(__file__).parents[1]
    skill = (root / "skills" / "code-brain" / "SKILL.md").read_text(encoding="utf-8")
    agent = (root / "skills" / "code-brain" / "agents" / "openai.yaml").read_text(encoding="utf-8")
    helper = root / "skills" / "code-brain" / "scripts" / "code_brain.py"

    assert skill.startswith("---\nname: code-brain\n")
    assert "TODO" not in skill
    assert len(skill.splitlines()) < 500
    assert "display_name:" in agent
    assert "default_prompt:" in agent
    assert helper.is_file()
    assert bundled_skill() == root / "skills" / "code-brain"
    assert (worker_context() / "Dockerfile").is_file()
