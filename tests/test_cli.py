from __future__ import annotations

import json
from pathlib import Path

from code_brain.cli import main


def test_cli_round_trip(tmp_path: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    source = tmp_path / "source"
    source.mkdir()
    (source / "hello.py").write_text("def greet():\n    return 'hello brain'\n", encoding="utf-8")
    brain = tmp_path / "brain"

    assert main(["init", "--brain", str(brain)]) == 0
    capsys.readouterr()
    assert main(["ingest", "--brain", str(brain), str(source), "--name", "demo"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["indexed"] == 1
    assert main(["query", "--brain", str(brain), "hello", "--source", "demo", "--json"]) == 0
    hits = json.loads(capsys.readouterr().out)
    assert hits[0]["citation"].startswith("demo:hello.py:L")
    digest = hits[0]["content_hash"]
    assert main(["object", "--brain", str(brain), digest, "--max-chars", "8", "--json"]) == 0
    immutable = json.loads(capsys.readouterr().out)
    assert immutable["sha256"] == digest
    assert immutable["text"] == "def gree"
    assert immutable["truncated"] is True
    assert immutable["end_line"] == 1

    assert main(["evidence", "--brain", str(brain), "hello", "--source", "demo"]) == 0
    evidence = json.loads(capsys.readouterr().out)
    assert evidence["hits"][0]["source"] == "demo"

    assert main(["graph", "--brain", str(brain), "--source", "demo"]) == 0
    graph = json.loads(capsys.readouterr().out)
    assert graph["node_count"] == 1

    assert main(["overview", "--brain", str(brain), "demo"]) == 0
    overview = json.loads(capsys.readouterr().out)
    assert overview["files"] == 1

    assert main(["insights", "--brain", str(brain), "--source", "demo"]) == 0
    assert json.loads(capsys.readouterr().out)

    assert main(["vocabulary", "--brain", str(brain)]) == 0
    assert "artifact-role" in json.loads(capsys.readouterr().out)


def test_cli_object_rejects_out_of_range_lines(tmp_path: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    source = tmp_path / "source"
    source.mkdir()
    (source / "one.txt").write_text("only one line\n", encoding="utf-8")
    brain = tmp_path / "brain"
    assert main(["ingest", "--brain", str(brain), str(source), "--name", "demo"]) == 0
    capsys.readouterr()
    from code_brain import Brain

    digest, _ = Brain(brain).store.file_object("demo", "one.txt") or ("", b"")
    assert main(["object", "--brain", str(brain), digest, "--start-line", "99"]) == 2
    assert "exceeds" in capsys.readouterr().err
