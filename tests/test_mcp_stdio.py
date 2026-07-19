from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from importlib.metadata import version
from pathlib import Path
from typing import TextIO

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from code_brain import Brain
from code_brain.mcp_server import MCP_SCHEMA_VERSION

PROJECT_ROOT = Path(__file__).parents[1]
READ_TOOLS = {
    "codebrain_dependency_graph",
    "codebrain_evidence_bundle",
    "codebrain_insight_vocabulary",
    "codebrain_insights",
    "codebrain_original_by_hash",
    "codebrain_query",
    "codebrain_read_chunk",
    "codebrain_source_overview",
    "codebrain_sources",
    "codebrain_stats",
}
ADMIN_TOOLS = {
    "codebrain_build_wiki",
    "codebrain_ingest_file",
    "codebrain_ingest_git",
    "codebrain_ingest_path",
    "codebrain_lint",
    "codebrain_update",
}


def _release_tuple(value: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", value)[:3])


def _server_parameters(
    brain: Path,
    *,
    profile: str,
    allow_roots: tuple[Path, ...] = (),
) -> StdioServerParameters:
    arguments = [
        "-m",
        "code_brain",
        "mcp",
        "--brain",
        str(brain),
        "--profile",
        profile,
    ]
    for root in allow_roots:
        arguments.extend(("--allow-root", str(root)))
    return StdioServerParameters(
        command=sys.executable,
        args=arguments,
        cwd=PROJECT_ROOT,
        env={"PYTHONUNBUFFERED": "1"},
    )


def _assert_envelope(payload: object) -> dict[str, object]:
    assert isinstance(payload, dict)
    assert payload["schema_version"] == MCP_SCHEMA_VERSION
    assert payload["ok"] is True
    assert payload["warnings"] == []
    return payload


def test_read_profile_real_stdio_initialize_list_call_and_resource(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "engine.py").write_text(
        "def fused_prefill(tokens: list[int]) -> int:\n    return sum(tokens)\n",
        encoding="utf-8",
    )
    brain_root = tmp_path / "brain"
    Brain(brain_root).ingest(source, name="demo")

    async def scenario(errlog: TextIO) -> None:
        async with (
            stdio_client(
                _server_parameters(brain_root, profile="read"),
                errlog=errlog,
            ) as (read_stream, write_stream),
            ClientSession(read_stream, write_stream) as session,
        ):
            initialized = await session.initialize()
            assert initialized.protocolVersion == "2025-11-25"
            assert initialized.serverInfo.name == "Code-Brain read"

            listed = await session.list_tools()
            assert {tool.name for tool in listed.tools} == READ_TOOLS
            assert all(tool.outputSchema is not None for tool in listed.tools)

            called = await session.call_tool(
                "codebrain_query",
                {
                    "query": "fused prefill",
                    "source": "demo",
                    "language": "python",
                    "max_chars": 4_000,
                },
            )
            assert called.isError is False
            envelope = _assert_envelope(called.structuredContent)
            hits = envelope["data"]
            assert isinstance(hits, list) and hits
            hit = hits[0]
            assert hit["source"] == "demo"
            assert hit["source_revision"]
            assert hit["content_hash"]
            assert hit["chunk_hash"]
            assert json.loads(called.content[0].text) == called.structuredContent  # type: ignore[union-attr]

            bundled = await session.call_tool(
                "codebrain_evidence_bundle",
                {
                    "task": "fused prefill",
                    "source": "demo",
                    "language": "python",
                    "max_chars": 2_000,
                },
            )
            assert bundled.isError is False
            bundle_data = _assert_envelope(bundled.structuredContent)["data"]
            assert bundle_data["hits"]  # type: ignore[index]
            assert bundle_data["used_chars"] <= 2_000  # type: ignore[index]

            insights = await session.call_tool(
                "codebrain_insights",
                {"source": "demo", "limit": 20},
            )
            assert insights.isError is False
            assert _assert_envelope(insights.structuredContent)["data"]

            vocabulary = await session.call_tool("codebrain_insight_vocabulary", {})
            assert vocabulary.isError is False
            assert "artifact-role" in _assert_envelope(vocabulary.structuredContent)["data"]

            graph = await session.call_tool("codebrain_dependency_graph", {"source": "demo"})
            assert graph.isError is False
            assert _assert_envelope(graph.structuredContent)["data"]["node_count"] == 1  # type: ignore[index]

            overview = await session.call_tool("codebrain_source_overview", {"source": "demo"})
            assert overview.isError is False
            assert _assert_envelope(overview.structuredContent)["data"]["files"] == 1  # type: ignore[index]

            templates = await session.list_resource_templates()
            assert [str(item.uriTemplate) for item in templates.resourceTemplates] == [
                "codebrain://chunk/{chunk_id}"
            ]
            resource = await session.read_resource(f"codebrain://chunk/{hit['chunk_id']}")
            assert len(resource.contents) == 1
            resource_payload = _assert_envelope(json.loads(resource.contents[0].text))
            assert resource_payload["data"]["chunk_hash"] == hit["chunk_hash"]  # type: ignore[index]

    mcp_version = _release_tuple(version("mcp"))
    assert mcp_version >= (1, 28, 1)
    assert mcp_version[0] == 1
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as errlog:
        anyio.run(scenario, errlog)
        errlog.seek(0)
        assert "Traceback" not in errlog.read()


def test_admin_profile_real_stdio_is_separate_and_can_ingest_allowlisted_path(
    tmp_path: Path,
) -> None:
    allowed_root = tmp_path / "allowed"
    source = allowed_root / "project"
    source.mkdir(parents=True)
    (source / "main.py").write_text("answer = 42\n", encoding="utf-8")
    upload = allowed_root / "single.ts"
    upload.write_text("export const uploadedValue = 7;\n", encoding="utf-8")
    outside = tmp_path / "outside.py"
    outside.write_text("outside = True\n", encoding="utf-8")
    brain_root = tmp_path / "brain"

    async def scenario(errlog: TextIO) -> None:
        async with (
            stdio_client(
                _server_parameters(brain_root, profile="admin", allow_roots=(allowed_root,)),
                errlog=errlog,
            ) as (read_stream, write_stream),
            ClientSession(read_stream, write_stream) as session,
        ):
            initialized = await session.initialize()
            assert initialized.serverInfo.name == "Code-Brain admin"

            listed = await session.list_tools()
            assert {tool.name for tool in listed.tools} == ADMIN_TOOLS
            assert READ_TOOLS.isdisjoint(tool.name for tool in listed.tools)
            assert (await session.list_resource_templates()).resourceTemplates == []
            upload_schema = next(
                tool.inputSchema for tool in listed.tools if tool.name == "codebrain_ingest_file"
            )
            assert set(upload_schema["required"]) == {"path", "name"}
            assert "content" not in upload_schema["properties"]
            assert "base64" not in upload_schema["properties"]

            ingested = await session.call_tool(
                "codebrain_ingest_path",
                {"path": str(source), "name": "admin-demo"},
            )
            assert ingested.isError is False
            ingest_envelope = _assert_envelope(ingested.structuredContent)
            assert ingest_envelope["data"]["indexed"] == 1  # type: ignore[index]

            uploaded = await session.call_tool(
                "codebrain_ingest_file",
                {
                    "path": str(upload),
                    "name": "admin-upload",
                    "relative_path": "examples/single.ts",
                },
            )
            assert uploaded.isError is False
            upload_envelope = _assert_envelope(uploaded.structuredContent)
            assert upload_envelope["data"]["indexed"] == 1  # type: ignore[index]

            denied = await session.call_tool(
                "codebrain_ingest_file",
                {"path": str(outside), "name": "outside-upload"},
            )
            assert denied.isError is True

            linted = await session.call_tool("codebrain_lint", {})
            assert linted.isError is False
            lint_envelope = _assert_envelope(linted.structuredContent)
            assert lint_envelope["data"]["ok"] is True  # type: ignore[index]

    with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as errlog:
        anyio.run(scenario, errlog)
        errlog.seek(0)
        assert "Traceback" not in errlog.read()


def test_stdio_stdout_contains_only_jsonrpc_messages(tmp_path: Path) -> None:
    messages = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "code-brain-protocol-test", "version": "1"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
    ]
    standard_input = "".join(
        json.dumps(message, separators=(",", ":")) + "\n" for message in messages
    )
    environment = os.environ.copy()
    environment["PYTHONUNBUFFERED"] = "1"
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "code_brain",
            "mcp",
            "--brain",
            str(tmp_path / "brain"),
            "--profile",
            "read",
        ],
        cwd=PROJECT_ROOT,
        env=environment,
        input=standard_input,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    lines = [line for line in completed.stdout.splitlines() if line]
    assert lines
    responses = [json.loads(line) for line in lines]
    assert all(response["jsonrpc"] == "2.0" for response in responses)
    response_ids = {response["id"] for response in responses}
    assert 1 in response_ids
    assert response_ids <= {1, 2}
    assert all("result" in response and "error" not in response for response in responses)
