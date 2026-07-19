from __future__ import annotations

import argparse
import json
import os
import sys
import unicodedata
from typing import Any

from . import __version__
from .brain import Brain
from .git_ingest import ingest_git
from .resources import build_worker_image, bundled_adapters, bundled_skill
from .sandbox import SandboxedBashWorker, SandboxJobFailed, SandboxUnavailable


def _json(value: Any) -> None:
    print(json.dumps(value, indent=2, sort_keys=True, ensure_ascii=True))


def _safe_terminal(value: str) -> str:
    output: list[str] = []
    for character in value:
        if character in {"\n", "\t"}:
            output.append(character)
        elif unicodedata.category(character).startswith("C"):
            output.append(f"\\u{ord(character):04x}")
        else:
            output.append(character)
    return "".join(output)


def _add_brain_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--brain",
        default=os.environ.get("CODE_BRAIN_HOME", ".code-brain"),
        help="state directory (default: CODE_BRAIN_HOME or .code-brain)",
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="code-brain",
        description="Provenance-bound repository wiki and retrieval memory.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subcommands = parser.add_subparsers(dest="command", required=True)

    initialize = subcommands.add_parser("init", help="initialize an empty brain")
    _add_brain_argument(initialize)

    ingest = subcommands.add_parser("ingest", help="ingest or incrementally update a local tree")
    _add_brain_argument(ingest)
    ingest.add_argument("path")
    ingest.add_argument("--name")
    ingest.add_argument("--max-file-bytes", type=int, default=2_000_000)
    ingest.add_argument("--max-files", type=int, default=100_000)
    ingest.add_argument("--max-total-bytes", type=int, default=2_000_000_000)
    ingest.add_argument("--force", action="store_true")

    ingest_file = subcommands.add_parser(
        "ingest-file", help="copy and index one file as a portable managed source"
    )
    _add_brain_argument(ingest_file)
    ingest_file.add_argument("path")
    ingest_file.add_argument("--name", required=True, help="stable logical source name")
    ingest_file.add_argument(
        "--relative-path",
        help="portable path stored inside the source (default: input filename)",
    )
    ingest_file.add_argument("--max-file-bytes", type=int, default=2_000_000)
    ingest_file.add_argument(
        "--overwrite",
        action="store_true",
        help="explicitly replace an existing managed source with this file",
    )

    ingest_git = subcommands.add_parser(
        "ingest-git", help="clone through the sandboxed Bash worker, then ingest"
    )
    _add_brain_argument(ingest_git)
    ingest_git.add_argument("url")
    ingest_git.add_argument("--destination", required=True)
    ingest_git.add_argument("--ref", default="main")
    ingest_git.add_argument("--name")
    ingest_git.add_argument("--backend", choices=("docker", "podman", "bubblewrap", "sandbox-exec"))
    ingest_git.add_argument("--image", default="code-brain-worker:0.1.0")
    ingest_git.add_argument("--max-file-bytes", type=int, default=2_000_000)
    ingest_git.add_argument("--max-files", type=int, default=100_000)
    ingest_git.add_argument("--max-total-bytes", type=int, default=2_000_000_000)

    update = subcommands.add_parser("update", help="re-index every registered local source")
    _add_brain_argument(update)
    update.add_argument("--force", action="store_true")

    query = subcommands.add_parser("query", help="retrieve compact, provenance-bound chunks")
    _add_brain_argument(query)
    query.add_argument("query")
    query.add_argument("--source")
    query.add_argument("--language")
    query.add_argument("--sector")
    query.add_argument("--facet")
    query.add_argument("--limit", type=int, default=8)
    query.add_argument("--max-chars", type=int, default=12_000)
    query.add_argument("--json", action="store_true")

    evidence = subcommands.add_parser(
        "evidence", help="retrieve a diversified task evidence bundle"
    )
    _add_brain_argument(evidence)
    evidence.add_argument("task")
    evidence.add_argument("--source")
    evidence.add_argument("--language")
    evidence.add_argument("--sector")
    evidence.add_argument("--limit", type=int, default=12)
    evidence.add_argument("--max-chars", type=int, default=12_000)
    evidence.add_argument("--per-family-candidates", type=int, default=4)

    graph = subcommands.add_parser("graph", help="extract a passive dependency-signal graph")
    _add_brain_argument(graph)
    graph.add_argument("--source")
    graph.add_argument("--max-files", type=int, default=20_000)
    graph.add_argument("--max-edges", type=int, default=200_000)
    graph.add_argument("--max-scan-bytes", type=int, default=20_000_000)

    overview = subcommands.add_parser(
        "overview", help="summarize one source and its architecture signals"
    )
    _add_brain_argument(overview)
    overview.add_argument("source")
    overview.add_argument("--hub-limit", type=int, default=12)
    overview.add_argument("--dependency-limit", type=int, default=40)
    overview.add_argument("--max-files", type=int, default=20_000)
    overview.add_argument("--max-edges", type=int, default=200_000)
    overview.add_argument("--max-scan-bytes", type=int, default=20_000_000)

    insights = subcommands.add_parser(
        "insights", help="list evidence-backed controlled-vocabulary observations"
    )
    _add_brain_argument(insights)
    insights.add_argument("--source")
    insights.add_argument("--path")
    insights.add_argument("--language")
    insights.add_argument("--axis")
    insights.add_argument("--value")
    insights.add_argument("--min-confidence", type=float, default=0.0)
    insights.add_argument("--limit", type=int, default=1_000)

    vocabulary = subcommands.add_parser(
        "vocabulary", help="show the versioned Code Knowledge Ontology vocabulary"
    )
    _add_brain_argument(vocabulary)

    show = subcommands.add_parser("show", help="show one indexed chunk by numeric ID")
    _add_brain_argument(show)
    show.add_argument("chunk_id", type=int)
    show.add_argument("--max-chars", type=int, default=20_000)

    original = subcommands.add_parser(
        "original", help="read a line range from the content-addressed original"
    )
    _add_brain_argument(original)
    original.add_argument("source")
    original.add_argument("path")
    original.add_argument("--start-line", type=int, default=1)
    original.add_argument("--end-line", type=int)
    original.add_argument("--max-chars", type=int, default=20_000)

    immutable = subcommands.add_parser(
        "object", help="read a line range from an immutable original by SHA-256"
    )
    _add_brain_argument(immutable)
    immutable.add_argument("sha256")
    immutable.add_argument("--start-line", type=int, default=1)
    immutable.add_argument("--end-line", type=int)
    immutable.add_argument("--max-chars", type=int, default=20_000)
    immutable.add_argument("--json", action="store_true")

    wiki = subcommands.add_parser("wiki", help="regenerate deterministic wiki navigation")
    _add_brain_argument(wiki)

    lint = subcommands.add_parser("lint", help="validate provenance, objects, chunks, and FTS")
    _add_brain_argument(lint)

    stats = subcommands.add_parser("stats", help="show corpus statistics")
    _add_brain_argument(stats)

    sources = subcommands.add_parser("sources", help="list source identity and revisions")
    _add_brain_argument(sources)

    worker = subcommands.add_parser("worker-status", help="inspect safe Bash sandbox backends")
    _add_brain_argument(worker)
    worker.add_argument("--image", default="code-brain-worker:0.1.0")

    worker_build = subcommands.add_parser("worker-build", help="build the bundled worker image")
    worker_build.add_argument("--runtime", choices=("docker", "podman"), default="docker")
    worker_build.add_argument("--image", default="code-brain-worker:0.1.0")

    subcommands.add_parser(
        "skill-path", help="print the bundled skill path for a harness installer"
    )
    subcommands.add_parser(
        "adapter-path", help="print the bundled Mio/Hermes/OpenClaw adapter directory"
    )

    mcp = subcommands.add_parser("mcp", help="run the canonical MCP stdio server")
    _add_brain_argument(mcp)
    mcp.add_argument("--profile", choices=("read", "admin"), default="read")
    mcp.add_argument(
        "--allow-root",
        action="append",
        default=[],
        help="local source root allowed for admin ingest; repeatable",
    )

    web = subcommands.add_parser("web", help="serve the secure loopback-only web UI")
    _add_brain_argument(web)
    web.add_argument("--host", default="127.0.0.1")
    web.add_argument("--port", type=int, default=8765)
    return parser


def _print_hits(hits: list[Any]) -> None:
    for hit in hits:
        marker = " truncated" if hit.truncated else ""
        print(
            _safe_terminal(f"[{hit.chunk_id}] {hit.citation} ({hit.language}/{hit.kind}){marker}")
        )
        if hit.symbol:
            print(_safe_terminal(f"symbol: {hit.symbol}"))
        print(_safe_terminal(hit.snippet))
        print()


def _run(args: argparse.Namespace) -> int:
    if args.command == "init":
        brain = Brain(args.brain)
        _json({"ok": True, "brain": str(brain.paths.root), "stats": brain.stats()})
        return 0
    if args.command == "worker-status":
        brain = Brain(args.brain)
        worker = SandboxedBashWorker(brain.paths.sources, image=args.image)
        statuses = [status.as_dict() for status in worker.statuses()]
        available = [item for item in statuses if item["available"]]
        _json(
            {
                "safe_backend_available": bool(available),
                "strong_backend_available": any(
                    item["isolation"] == "strong" for item in available
                ),
                "backends": statuses,
            }
        )
        return 0 if available else 2
    if args.command == "worker-build":
        build_worker_image(runtime=args.runtime, image=args.image)
        _json({"ok": True, "runtime": args.runtime, "image": args.image})
        return 0
    if args.command == "skill-path":
        print(bundled_skill())
        return 0
    if args.command == "adapter-path":
        print(bundled_adapters())
        return 0
    if args.command == "mcp":
        from .mcp_server import run_mcp

        run_mcp(
            brain_root=args.brain,
            profile=args.profile,
            allow_roots=tuple(args.allow_root),
        )
        return 0
    if args.command == "web":
        from .web import main as web_main

        return web_main(["--brain", args.brain, "--host", args.host, "--port", str(args.port)])

    brain = Brain(args.brain)
    if args.command == "ingest":
        report = brain.ingest(
            args.path,
            name=args.name,
            max_file_bytes=args.max_file_bytes,
            max_files=args.max_files,
            max_total_bytes=args.max_total_bytes,
            force=args.force,
        )
        _json(report.as_dict())
        return 0
    if args.command == "ingest-file":
        report = brain.ingest_file(
            args.path,
            name=args.name,
            relative_path=args.relative_path,
            max_file_bytes=args.max_file_bytes,
            overwrite=args.overwrite,
        )
        _json(report.as_dict())
        return 0
    if args.command == "ingest-git":
        report, result = ingest_git(
            brain,
            url=args.url,
            destination=args.destination,
            ref=args.ref,
            name=args.name or args.destination,
            backend=args.backend,
            image=args.image,
            max_file_bytes=args.max_file_bytes,
            max_files=args.max_files,
            max_total_bytes=args.max_total_bytes,
        )
        _json(
            {
                "sandbox": {
                    "backend": result.backend,
                    "elapsed_seconds": result.elapsed_seconds,
                },
                "ingest": report.as_dict(),
            }
        )
        return 0
    if args.command == "update":
        _json([report.as_dict() for report in brain.update(force=args.force)])
        return 0
    if args.command == "query":
        hits = brain.query(
            args.query,
            source=args.source,
            language=args.language,
            sector=args.sector,
            facet=args.facet,
            limit=args.limit,
            max_chars=args.max_chars,
        )
        if args.json:
            _json([hit.as_dict() for hit in hits])
        else:
            _print_hits(hits)
        return 0
    if args.command == "evidence":
        _json(
            brain.evidence_bundle(
                args.task,
                source=args.source,
                language=args.language,
                sector=args.sector,
                limit=args.limit,
                max_chars=args.max_chars,
                per_family_candidates=args.per_family_candidates,
            ).as_dict()
        )
        return 0
    if args.command == "graph":
        _json(
            brain.dependency_graph(
                source=args.source,
                max_files=args.max_files,
                max_edges=args.max_edges,
                max_scan_bytes=args.max_scan_bytes,
            ).as_dict()
        )
        return 0
    if args.command == "overview":
        _json(
            brain.source_overview(
                args.source,
                hub_limit=args.hub_limit,
                dependency_limit=args.dependency_limit,
                max_files=args.max_files,
                max_edges=args.max_edges,
                max_scan_bytes=args.max_scan_bytes,
            ).as_dict()
        )
        return 0
    if args.command == "insights":
        _json(
            [
                insight.as_dict()
                for insight in brain.insights(
                    source=args.source,
                    path=args.path,
                    language=args.language,
                    axis=args.axis,
                    value=args.value,
                    min_confidence=args.min_confidence,
                    limit=args.limit,
                )
            ]
        )
        return 0
    if args.command == "vocabulary":
        _json(brain.insight_vocabulary())
        return 0
    if args.command == "show":
        hit = brain.store.chunk_by_id(args.chunk_id)
        if hit is None:
            print(f"unknown chunk: {args.chunk_id}", file=sys.stderr)
            return 1
        limited = brain.limit_hit(hit, args.max_chars)
        print(
            _safe_terminal(
                f"{limited.citation} sha256:{limited.content_hash} "
                f"chunk:{limited.chunk_hash} truncated={str(limited.truncated).lower()}"
            )
        )
        print(_safe_terminal(limited.snippet))
        return 0
    if args.command == "original":
        if args.start_line < 1 or (args.end_line is not None and args.end_line < args.start_line):
            raise ValueError("invalid line range")
        record = brain.store.file_object(args.source, args.path)
        if record is None:
            print(f"unknown source/path: {args.source}:{args.path}", file=sys.stderr)
            return 1
        digest, raw = record
        lines = raw.decode("utf-8").splitlines()
        if args.start_line > len(lines):
            raise ValueError(f"start line {args.start_line} exceeds the file's {len(lines)} lines")
        if args.max_chars < 1:
            raise ValueError("max_chars must be positive")
        requested_end = min(args.end_line or len(lines), len(lines))
        full = "\n".join(lines[args.start_line - 1 : requested_end])
        selected = full[: args.max_chars]
        returned_lines = max(1, len(selected.splitlines()))
        effective_end = min(requested_end, args.start_line + returned_lines - 1)
        citation = f"{args.source}:{args.path}:L{args.start_line}-L{effective_end}"
        print(
            _safe_terminal(
                f"{citation} sha256:{digest} truncated={str(len(selected) < len(full)).lower()}"
            )
        )
        print(_safe_terminal(selected))
        return 0
    if args.command == "object":
        result = brain.original_by_hash(
            args.sha256,
            start_line=args.start_line,
            end_line=args.end_line,
            max_chars=args.max_chars,
        )
        if args.json:
            _json(result)
        else:
            print(
                _safe_terminal(
                    f"sha256:{result['sha256']}:L{result['start_line']}-L{result['end_line']} "
                    f"truncated={str(result['truncated']).lower()}"
                )
            )
            print(_safe_terminal(str(result["text"])))
        return 0
    if args.command == "wiki":
        _json(brain.build_wiki())
        return 0
    if args.command == "lint":
        report = brain.lint()
        _json(report)
        return 0 if report["ok"] else 1
    if args.command == "stats":
        _json(brain.stats())
        return 0
    if args.command == "sources":
        _json(brain.sources())
        return 0
    raise AssertionError(args.command)


def main(argv: list[str] | None = None) -> int:
    try:
        return _run(_parser().parse_args(argv))
    except (ValueError, FileNotFoundError, SandboxUnavailable, SandboxJobFailed) as error:
        print(f"error: {_safe_terminal(str(error))}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
