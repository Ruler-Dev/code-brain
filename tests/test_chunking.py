from code_brain.chunking import chunk_text
from code_brain.languages import classify_facets, classify_sector, detect_language


def test_python_symbols_preserve_line_provenance() -> None:
    chunks = chunk_text("x = 1\n\ndef answer():\n    return 42\n", "python")
    symbol = next(chunk for chunk in chunks if chunk.symbol == "answer")
    assert symbol.kind == "function"
    assert (symbol.start_line, symbol.end_line) == (3, 4)


def test_taxonomy_detects_threejs_game_frontend() -> None:
    text = "import * as THREE from 'three.js';\nconst shader = new ShaderMaterial();"
    assert classify_sector("src/game.ts", text) in {"frontend", "game-development"}
    assert "implementation" in classify_facets("src/game.ts", text)
    assert detect_language(__import__("pathlib").Path("game.ts")) == "typescript"
    assert detect_language(__import__("pathlib").Path("README")) == "markdown"
