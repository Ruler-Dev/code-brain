from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from typing import Any

from .models import Insight, InsightEvidence

ONTOLOGY_VERSION = "code-brain-ontology/1"
EXTRACTOR_NAME = "deterministic-signals"
MAX_SCAN_CHARS = 250_000
MAX_SCAN_LINES = 20_000
MAX_EVIDENCE_PER_INSIGHT = 4
MAX_INSIGHTS_PER_FILE = 128

CONTROLLED_VOCABULARY: dict[str, frozenset[str]] = {
    "artifact-role": frozenset(
        {
            "benchmark",
            "build",
            "cli",
            "configuration",
            "deployment",
            "documentation",
            "example",
            "library",
            "migration",
            "service",
            "source",
            "test",
            "ui",
        }
    ),
    "paradigm": frozenset(
        {
            "concurrent",
            "declarative",
            "functional",
            "metaprogramming",
            "object-oriented",
            "procedural",
            "reactive",
        }
    ),
    "interface": frozenset(
        {
            "class",
            "cli",
            "database",
            "event",
            "file-format",
            "function",
            "http",
            "module",
            "rpc",
            "ui-component",
        }
    ),
    "technique": frozenset(
        {
            "async-io",
            "batching",
            "cache",
            "idempotency",
            "memoization",
            "pooling",
            "retry",
            "scheduling",
            "streaming",
            "transactions",
            "vectorization",
        }
    ),
    "quality-signal": frozenset(
        {
            "accessibility-evidence",
            "benchmark-evidence",
            "determinism-evidence",
            "documentation-evidence",
            "error-handling-evidence",
            "resource-bounds-evidence",
            "test-assertion-evidence",
            "type-safety-evidence",
        }
    ),
    "failure-mode": frozenset(
        {
            "deadlock",
            "injection",
            "memory-leak",
            "overflow",
            "partial-write",
            "race",
            "retry-exhaustion",
            "schema-drift",
            "stale-cache",
            "timeout",
            "ux-ambiguity",
        }
    ),
    "evidence-kind": frozenset(
        {
            "benchmark",
            "configuration",
            "documentation",
            "integration-test",
            "migration",
            "profile",
            "property-test",
            "source",
            "trace",
            "unit-test",
        }
    ),
    "maturity": frozenset(
        {
            "compatibility-shim",
            "deprecated",
            "example",
            "production-signal",
            "prototype",
            "sketch",
        }
    ),
    "portability": frozenset(
        {
            "android",
            "browser",
            "container",
            "ios",
            "linux",
            "macos",
            "posix",
            "wasm",
            "windows",
        }
    ),
    "dependency-role": frozenset(
        {
            "build",
            "development",
            "generated",
            "optional",
            "peer",
            "platform",
            "runtime",
            "vendored",
        }
    ),
    "license-signal": frozenset(
        {
            "copyright-notice",
            "license-file",
            "license-text",
            "spdx-declaration",
        }
    ),
}


@dataclass(frozen=True, slots=True)
class _PathRule:
    axis: str
    value: str
    pattern: re.Pattern[str]
    confidence: float
    signal: str


@dataclass(frozen=True, slots=True)
class _ContentRule:
    axis: str
    value: str
    pattern: re.Pattern[str]
    confidence: float
    signal: str
    languages: frozenset[str] = frozenset()


def _path_rule(axis: str, value: str, pattern: str, confidence: float, signal: str) -> _PathRule:
    return _PathRule(axis, value, re.compile(pattern, re.IGNORECASE), confidence, signal)


def _content_rule(
    axis: str,
    value: str,
    pattern: str,
    confidence: float,
    signal: str,
    *languages: str,
) -> _ContentRule:
    return _ContentRule(
        axis,
        value,
        re.compile(pattern, re.IGNORECASE),
        confidence,
        signal,
        frozenset(languages),
    )


_PATH_RULES = (
    _path_rule(
        "artifact-role",
        "test",
        r"(^|/)(tests?|specs?)(/|$)|(^|/)(test_[^/]+|[^/]+\.(test|spec)\.[^/]+)$",
        0.99,
        "path:test-file",
    ),
    _path_rule(
        "artifact-role",
        "benchmark",
        r"(^|/)(benchmarks?|benches?)(/|$)|(^|/)bench_[^/]+$",
        0.99,
        "path:benchmark",
    ),
    _path_rule(
        "artifact-role",
        "documentation",
        r"(^|/)(docs?|readme|changelog|contributing)(/|\.|$)|\.(md|rst)$",
        0.97,
        "path:documentation",
    ),
    _path_rule(
        "artifact-role", "example", r"(^|/)(examples?|samples?|demos?)(/|$)", 0.98, "path:example"
    ),
    _path_rule(
        "artifact-role",
        "migration",
        r"(^|/)(migrations?|alembic/versions)(/|$)",
        0.98,
        "path:migration",
    ),
    _path_rule(
        "artifact-role",
        "build",
        r"(^|/)(makefile|cmakelists\.txt|pyproject\.toml|cargo\.toml|build\.gradle|package\.json)$",
        0.95,
        "path:build-manifest",
    ),
    _path_rule(
        "artifact-role",
        "deployment",
        r"(^|/)(dockerfile|compose\.ya?ml|k8s|kubernetes|terraform|deploy)(/|\.|$)",
        0.96,
        "path:deployment",
    ),
    _path_rule(
        "artifact-role",
        "configuration",
        r"\.(toml|ya?ml|json|ini|cfg)$|(^|/)(\.env\.example|tsconfig\.json)$",
        0.88,
        "path:configuration",
    ),
    _path_rule(
        "artifact-role",
        "cli",
        r"(^|/)(cli|command|commands)(\.[^/]+|/)|(^|/)__main__\.py$",
        0.92,
        "path:cli",
    ),
    _path_rule(
        "artifact-role",
        "ui",
        r"(^|/)(components?|views?|screens?|widgets?|ui)(/|$)|\.(tsx|jsx|vue|svelte|css|scss)$",
        0.82,
        "path:ui",
    ),
    _path_rule(
        "evidence-kind",
        "unit-test",
        r"(^|/)(tests?|specs?)(/|$)|(^|/)(test_[^/]+|[^/]+\.(test|spec)\.[^/]+)$",
        0.96,
        "path:unit-test",
    ),
    _path_rule(
        "evidence-kind",
        "integration-test",
        r"(^|/)(integration|e2e|end-to-end)(/|[-_.])",
        0.98,
        "path:integration-test",
    ),
    _path_rule(
        "evidence-kind",
        "benchmark",
        r"(^|/)(benchmarks?|benches?)(/|$)|(^|/)bench_[^/]+$",
        0.98,
        "path:benchmark-evidence",
    ),
    _path_rule(
        "evidence-kind",
        "documentation",
        r"(^|/)(docs?|readme|changelog|contributing)(/|\.|$)|\.(md|rst)$",
        0.97,
        "path:documentation-evidence",
    ),
    _path_rule(
        "evidence-kind",
        "migration",
        r"(^|/)(migrations?|alembic/versions)(/|$)",
        0.98,
        "path:migration-evidence",
    ),
    _path_rule(
        "maturity",
        "example",
        r"(^|/)(examples?|samples?|demos?)(/|$)",
        0.98,
        "path:example-maturity",
    ),
    _path_rule(
        "maturity",
        "prototype",
        r"(^|/)(experimental|experiments?|prototype|research)(/|$)",
        0.86,
        "path:prototype",
    ),
    _path_rule(
        "maturity",
        "compatibility-shim",
        r"(^|/)(compat|compatibility|polyfills?|shims?)(/|[-_.])",
        0.94,
        "path:compatibility-shim",
    ),
    _path_rule(
        "portability", "container", r"(^|/)(dockerfile|compose\.ya?ml)$", 0.99, "path:container"
    ),
    _path_rule(
        "dependency-role",
        "development",
        r"(^|/)(requirements[-_.]dev|dev-requirements|package-lock|pnpm-lock|yarn\.lock)",
        0.88,
        "path:development-dependency",
    ),
    _path_rule(
        "dependency-role",
        "vendored",
        r"(^|/)(vendor|vendored|third_party)(/|$)",
        0.99,
        "path:vendored",
    ),
    _path_rule(
        "dependency-role",
        "generated",
        r"(^|/)(generated|gen)(/|$)|\.(generated|g)\.[^/]+$",
        0.91,
        "path:generated",
    ),
    _path_rule(
        "license-signal",
        "license-file",
        r"(^|/)(licen[cs]e|copying|notice)(\.[^/]*)?$",
        0.99,
        "path:license-file",
    ),
)


_CONTENT_RULES = (
    _content_rule(
        "artifact-role",
        "service",
        r"@(?:app|router)\.(?:get|post|put|patch|delete)\b|\b(?:grpc|fastapi|express\()\b",
        0.88,
        "content:service-entrypoint",
    ),
    _content_rule(
        "artifact-role",
        "library",
        r"\b__all__\s*=|\b(?:export\s+(?:default\s+)?(?:class|function|const)|pub\s+(?:fn|struct|trait))\b",
        0.79,
        "content:public-library-surface",
    ),
    _content_rule(
        "artifact-role",
        "cli",
        r"\b(?:argparse\.ArgumentParser|click\.command|typer\.Typer|commander\.Command)\b",
        0.96,
        "content:cli-framework",
    ),
    _content_rule(
        "paradigm",
        "object-oriented",
        r"^\s*(?:public\s+|private\s+|export\s+)?class\s+[A-Za-z_]\w*|^\s*(?:struct|trait|interface|record)\s+[A-Za-z_]\w*",
        0.93,
        "content:type-declaration",
    ),
    _content_rule(
        "paradigm",
        "functional",
        r"\b(?:functools|lru_cache|partial|compose|fold|reduce)\b|\.(?:map|filter|reduce)\(",
        0.76,
        "content:functional-construct",
    ),
    _content_rule(
        "paradigm",
        "reactive",
        r"\b(?:react|rxjs|reactive|observable|swiftui|combine)\b|\b(?:computed|useEffect|useState)\s*\(",
        0.82,
        "content:reactive-framework",
    ),
    _content_rule(
        "paradigm",
        "concurrent",
        r"\b(?:async\s+def|async\s+function|await\s+|mutex|semaphore|channel|threadpool|taskgroup)\b",
        0.91,
        "content:concurrency-primitive",
    ),
    _content_rule(
        "paradigm",
        "metaprogramming",
        r"\b(?:metaclass|macro_rules!|reflection|reflect\.|__getattr__|typeid)\b",
        0.87,
        "content:metaprogramming-primitive",
    ),
    _content_rule(
        "interface",
        "function",
        r"^\s*(?:async\s+)?def\s+[A-Za-z_]\w*|^\s*(?:export\s+)?(?:async\s+)?function\s+[A-Za-z_$][\w$]*|^\s*(?:pub\s+)?fn\s+[A-Za-z_]\w*",
        0.98,
        "content:function-declaration",
    ),
    _content_rule(
        "interface",
        "class",
        r"^\s*(?:public\s+|private\s+|export\s+)?(?:class|interface|struct|record|trait)\s+[A-Za-z_]\w*",
        0.97,
        "content:class-interface-declaration",
    ),
    _content_rule(
        "interface",
        "module",
        r"\b(?:__all__\s*=|export\s+(?:default\s+)?|module\s+[A-Za-z_])",
        0.82,
        "content:module-surface",
    ),
    _content_rule(
        "interface",
        "cli",
        r"\b(?:ArgumentParser|click\.command|Typer\(|Command\()",
        0.94,
        "content:cli-interface",
    ),
    _content_rule(
        "interface",
        "http",
        r"@(?:app|router)\.(?:get|post|put|patch|delete)\b|\b(?:router|app)\.(?:get|post|put|patch|delete)\(",
        0.96,
        "content:http-route",
    ),
    _content_rule(
        "interface",
        "rpc",
        r"\b(?:grpc|rpc\s+\w+|service\s+\w+\s*\{)",
        0.91,
        "content:rpc-interface",
    ),
    _content_rule(
        "interface",
        "event",
        r"\b(?:addEventListener|dispatchEvent|EventEmitter|emit\(|subscribe\()",
        0.84,
        "content:event-interface",
    ),
    _content_rule(
        "interface",
        "database",
        r"\b(?:CREATE\s+TABLE|ALTER\s+TABLE|SELECT\s+.+\s+FROM|sqlalchemy|DbContext)\b",
        0.86,
        "content:database-interface",
    ),
    _content_rule(
        "interface",
        "ui-component",
        r"\b(?:React\.Component|defineComponent|@Component|SwiftUI\.View)\b|^\s*(?:export\s+)?function\s+[A-Z][A-Za-z0-9_]*\s*\(",
        0.87,
        "content:ui-component",
    ),
    _content_rule(
        "technique", "cache", r"\b(?:cache|cached|lru_cache|memoized?)\b", 0.88, "content:cache"
    ),
    _content_rule(
        "technique",
        "memoization",
        r"\b(?:memoiz(?:e|ed|ation)|lru_cache)\b",
        0.93,
        "content:memoization",
    ),
    _content_rule(
        "technique", "batching", r"\b(?:batch|batched|microbatch)\b", 0.86, "content:batching"
    ),
    _content_rule(
        "technique",
        "vectorization",
        r"\b(?:vectoriz(?:e|ed|ation)|simd|vmap)\b",
        0.91,
        "content:vectorization",
    ),
    _content_rule(
        "technique",
        "streaming",
        r"\b(?:streaming|async\s+generator|yield\s+from|ReadableStream)\b",
        0.84,
        "content:streaming",
    ),
    _content_rule(
        "technique",
        "pooling",
        r"\b(?:connection\s+pool|threadpool|worker\s+pool|object\s+pool)\b",
        0.88,
        "content:pooling",
    ),
    _content_rule("technique", "retry", r"\b(?:retry|retries|backoff)\b", 0.88, "content:retry"),
    _content_rule(
        "technique",
        "idempotency",
        r"\b(?:idempotent|idempotency[-_ ]key)\b",
        0.96,
        "content:idempotency",
    ),
    _content_rule(
        "technique",
        "transactions",
        r"\b(?:BEGIN\s+(?:IMMEDIATE|TRANSACTION)|COMMIT\b|ROLLBACK\b|transactional)\b",
        0.93,
        "content:transaction",
    ),
    _content_rule(
        "technique",
        "scheduling",
        r"\b(?:scheduler|schedule_at|cron|priority\s+queue)\b",
        0.82,
        "content:scheduling",
    ),
    _content_rule(
        "technique",
        "async-io",
        r"\b(?:asyncio|anyio|async\s+def|await\s+|io_uring)\b",
        0.91,
        "content:async-io",
    ),
    _content_rule(
        "quality-signal",
        "test-assertion-evidence",
        r"\b(?:assert|expect\(|assertEquals|XCTAssert)\b",
        0.94,
        "content:test-assertion",
    ),
    _content_rule(
        "quality-signal",
        "benchmark-evidence",
        r"\b(?:benchmark|criterion::|pytest\.mark\.benchmark|tokens_per_second)\b",
        0.91,
        "content:benchmark-measurement",
    ),
    _content_rule(
        "quality-signal",
        "error-handling-evidence",
        r"\b(?:try:|except\s+\w+|catch\s*\(|Result<|raise\s+\w+)\b",
        0.83,
        "content:error-handling",
    ),
    _content_rule(
        "quality-signal",
        "accessibility-evidence",
        r"\b(?:aria-[a-z-]+|WCAG|axe-core|accessibilityLabel)\b",
        0.96,
        "content:accessibility",
    ),
    _content_rule(
        "quality-signal",
        "type-safety-evidence",
        r"\b(?:strictNullChecks|mypy|py\.typed|noImplicitAny|Protocol\b)\b",
        0.92,
        "content:type-safety",
    ),
    _content_rule(
        "quality-signal",
        "documentation-evidence",
        r"^\s*(?:#{1,6}\s+|///\s+|/\*\*|\"\"\"|'''|@param\b)",
        0.78,
        "content:documentation",
    ),
    _content_rule(
        "quality-signal",
        "resource-bounds-evidence",
        r"\b(?:timeout_seconds|max_(?:bytes|files|chars)|memory_mb|pids_limit|rate_limit)\b",
        0.92,
        "content:resource-bound",
    ),
    _content_rule(
        "quality-signal",
        "determinism-evidence",
        r"\b(?:deterministic|random_seed|stable_sort|SOURCE_DATE_EPOCH)\b",
        0.89,
        "content:determinism",
    ),
    _content_rule(
        "failure-mode",
        "timeout",
        r"\b(?:TimeoutError|timeout|timed\s+out)\b",
        0.9,
        "content:timeout-mode",
    ),
    _content_rule(
        "failure-mode",
        "race",
        r"\b(?:race\s+condition|data\s+race|ThreadSanitizer)\b",
        0.94,
        "content:race-mode",
    ),
    _content_rule(
        "failure-mode",
        "memory-leak",
        r"\b(?:memory\s+leak|leak\s+detector|LeakSanitizer)\b",
        0.95,
        "content:memory-leak-mode",
    ),
    _content_rule(
        "failure-mode", "deadlock", r"\bdeadlock(?:ed)?\b", 0.96, "content:deadlock-mode"
    ),
    _content_rule(
        "failure-mode",
        "injection",
        r"\b(?:sql|command|prompt|code)\s+injection\b",
        0.93,
        "content:injection-mode",
    ),
    _content_rule(
        "failure-mode",
        "overflow",
        r"\b(?:overflow|OverflowError|checked_add)\b",
        0.88,
        "content:overflow-mode",
    ),
    _content_rule(
        "failure-mode",
        "stale-cache",
        r"\bstale[-_ ]cache\b|\bcache\s+invalidation\b",
        0.94,
        "content:stale-cache-mode",
    ),
    _content_rule(
        "failure-mode",
        "partial-write",
        r"\b(?:partial[-_ ]write|torn[-_ ]write|atomic\s+replace)\b",
        0.9,
        "content:partial-write-mode",
    ),
    _content_rule(
        "failure-mode",
        "schema-drift",
        r"\bschema[-_ ]drift\b|\bmigration\s+mismatch\b",
        0.94,
        "content:schema-drift-mode",
    ),
    _content_rule(
        "failure-mode",
        "ux-ambiguity",
        r"\b(?:ambiguous\s+(?:ui|ux|label)|ux\s+ambiguity)\b",
        0.91,
        "content:ux-ambiguity-mode",
    ),
    _content_rule(
        "failure-mode",
        "retry-exhaustion",
        r"\b(?:retry|retries)\s+exhausted\b|\bmax_retries\b",
        0.91,
        "content:retry-exhaustion-mode",
    ),
    _content_rule(
        "evidence-kind",
        "property-test",
        r"\b(?:hypothesis|quickcheck|proptest|property[-_ ]based)\b",
        0.97,
        "content:property-test",
    ),
    _content_rule(
        "evidence-kind",
        "profile",
        r"\b(?:cProfile|py-spy|perfetto|instruments|flamegraph|profiler)\b",
        0.93,
        "content:profile-evidence",
    ),
    _content_rule(
        "evidence-kind",
        "trace",
        r"\b(?:opentelemetry|traceparent|distributed\s+trace|span_id)\b",
        0.92,
        "content:trace-evidence",
    ),
    _content_rule(
        "maturity",
        "sketch",
        r"\b(?:TODO|FIXME|placeholder|not\s+implemented|stub)\b",
        0.68,
        "content:sketch-marker",
    ),
    _content_rule(
        "maturity",
        "prototype",
        r"\b(?:prototype|experimental|proof[-_ ]of[-_ ]concept)\b",
        0.82,
        "content:prototype-marker",
    ),
    _content_rule(
        "maturity",
        "production-signal",
        r"\b(?:production[-_ ]ready|production\s+deployment|service\s+level\s+objective)\b",
        0.83,
        "content:production-marker",
    ),
    _content_rule(
        "maturity",
        "deprecated",
        r"\b(?:@deprecated|DeprecationWarning|deprecated\s+since)\b",
        0.97,
        "content:deprecated-marker",
    ),
    _content_rule(
        "maturity",
        "compatibility-shim",
        r"\b(?:compatibility\s+shim|polyfill|backport)\b",
        0.91,
        "content:compatibility-marker",
    ),
    _content_rule(
        "portability",
        "browser",
        r"\b(?:window\.|document\.|navigator\.|WebGL|WebGPU|localStorage)\b",
        0.89,
        "content:browser-platform",
    ),
    _content_rule(
        "portability",
        "macos",
        r"\b(?:macOS|Darwin|__APPLE__|AppKit)\b",
        0.95,
        "content:macos-platform",
    ),
    _content_rule(
        "portability",
        "linux",
        r"\b(?:__linux__|Linux-only|linux/|epoll)\b",
        0.94,
        "content:linux-platform",
    ),
    _content_rule(
        "portability",
        "windows",
        r"\b(?:Windows|Win32|_WIN32|winreg|CreateProcessW)\b",
        0.94,
        "content:windows-platform",
    ),
    _content_rule(
        "portability", "ios", r"\b(?:UIKit|iOS|UIApplication)\b", 0.95, "content:ios-platform"
    ),
    _content_rule(
        "portability",
        "android",
        r"\b(?:android\.|Android|Jetpack\s+Compose)\b",
        0.94,
        "content:android-platform",
    ),
    _content_rule(
        "portability",
        "wasm",
        r"\b(?:WebAssembly|wasm32|wasm-bindgen)\b",
        0.97,
        "content:wasm-platform",
    ),
    _content_rule(
        "portability",
        "posix",
        r"\b(?:POSIX|unistd\.h|os\.name\s*==\s*[\"']posix[\"'])\b",
        0.95,
        "content:posix-platform",
    ),
    _content_rule(
        "dependency-role",
        "runtime",
        r"^\s*[\"']?dependencies[\"']?\s*[:=]",
        0.94,
        "content:runtime-dependencies",
    ),
    _content_rule(
        "dependency-role",
        "development",
        r"^\s*[\"']?(?:devDependencies|development)[\"']?\s*[:=]",
        0.96,
        "content:development-dependencies",
    ),
    _content_rule(
        "dependency-role",
        "build",
        r"^\s*(?:\[build-system\]|build-system\s*=|buildDependencies\s*:)",
        0.96,
        "content:build-dependencies",
    ),
    _content_rule(
        "dependency-role",
        "peer",
        r"^\s*[\"']?peerDependencies[\"']?\s*:",
        0.98,
        "content:peer-dependencies",
    ),
    _content_rule(
        "dependency-role",
        "optional",
        r"^\s*[\"']?optionalDependencies[\"']?\s*:|\boptional\s*=\s*true\b",
        0.94,
        "content:optional-dependencies",
    ),
    _content_rule(
        "dependency-role",
        "platform",
        r"\b(?:sys_platform|platform_system|os_name|target_os)\b",
        0.9,
        "content:platform-dependency",
    ),
    _content_rule(
        "dependency-role",
        "generated",
        r"\b(?:generated\s+file|do\s+not\s+edit|automatically\s+generated)\b",
        0.97,
        "content:generated-marker",
    ),
    _content_rule(
        "license-signal",
        "spdx-declaration",
        r"SPDX-License-Identifier\s*:\s*[A-Za-z0-9.+-]+",
        0.99,
        "content:spdx-declaration",
    ),
    _content_rule(
        "license-signal",
        "copyright-notice",
        r"(?:Copyright|©)\s+(?:\(c\)\s*)?\d{4}",
        0.97,
        "content:copyright-notice",
    ),
    _content_rule(
        "license-signal",
        "license-text",
        r"\b(?:MIT License|Apache License, Version 2\.0|GNU GENERAL PUBLIC LICENSE)\b",
        0.98,
        "content:license-text",
    ),
)

_DECLARATIVE_LANGUAGES = frozenset(
    {"cmake", "css", "dockerfile", "html", "json", "makefile", "toml", "xml", "yaml"}
)
_PROCEDURAL_LANGUAGES = frozenset({"c", "cpp", "go", "shell"})
_DOCUMENTATION_LANGUAGES = frozenset({"markdown", "rst"})
_CONFIGURATION_LANGUAGES = frozenset(
    {"cmake", "dockerfile", "json", "makefile", "toml", "xml", "yaml"}
)


def controlled_vocabulary() -> dict[str, tuple[str, ...]]:
    return {axis: tuple(sorted(values)) for axis, values in sorted(CONTROLLED_VOCABULARY.items())}


def encode_evidence(evidence: tuple[InsightEvidence, ...]) -> str:
    return json.dumps([item.as_dict() for item in evidence], sort_keys=True, separators=(",", ":"))


def decode_evidence(payload: str) -> tuple[InsightEvidence, ...]:
    value = json.loads(payload)
    if not isinstance(value, list):
        raise ValueError("insight evidence must be a JSON list")
    if any(not isinstance(item, dict) for item in value):
        raise ValueError("insight evidence entries must be JSON objects")
    return tuple(InsightEvidence.from_dict(item) for item in value)


def insight_errors(insight: Insight, *, line_count: int) -> tuple[str, ...]:
    errors: list[str] = []
    values = CONTROLLED_VOCABULARY.get(insight.axis)
    if values is None:
        errors.append("unknown-axis")
    elif insight.value not in values:
        errors.append("unknown-value")
    if not math.isfinite(insight.confidence) or not 0.0 <= insight.confidence <= 1.0:
        errors.append("invalid-confidence")
    if insight.extractor != EXTRACTOR_NAME:
        errors.append("unknown-extractor")
    if insight.version != ONTOLOGY_VERSION:
        errors.append("unknown-version")
    if not insight.evidence or len(insight.evidence) > MAX_EVIDENCE_PER_INSIGHT:
        errors.append("invalid-evidence-count")
    observed_evidence: set[tuple[object, ...]] = set()
    for evidence in insight.evidence:
        evidence_identity = (
            evidence.origin,
            evidence.signal,
            evidence.start_line,
            evidence.end_line,
        )
        if evidence_identity in observed_evidence:
            errors.append("duplicate-evidence")
        observed_evidence.add(evidence_identity)
        if evidence.origin not in {"content", "metadata", "path"}:
            errors.append("invalid-evidence-origin")
        if not evidence.signal or len(evidence.signal) > 128:
            errors.append("invalid-evidence-signal")
        if evidence.origin == "content":
            if (
                evidence.start_line is None
                or evidence.end_line is None
                or evidence.start_line < 1
                or evidence.end_line < evidence.start_line
                or evidence.end_line > max(1, line_count)
            ):
                errors.append("invalid-evidence-range")
        elif evidence.start_line is not None or evidence.end_line is not None:
            errors.append("unexpected-evidence-range")
    return tuple(sorted(set(errors)))


def extract_insights(relative_path: str, language: str, content: str) -> tuple[Insight, ...]:
    """Extract bounded, deterministic signals; no result is an assessment of code quality."""

    found: dict[tuple[str, str], list[tuple[float, InsightEvidence]]] = {}

    def add(
        axis: str,
        value: str,
        confidence: float,
        evidence: InsightEvidence,
    ) -> None:
        if value not in CONTROLLED_VOCABULARY.get(axis, frozenset()):
            raise ValueError(f"ontology rule emitted uncontrolled value {axis}:{value}")
        bucket = found.setdefault((axis, value), [])
        key = (evidence.origin, evidence.signal, evidence.start_line, evidence.end_line)
        if all(
            key != (item.origin, item.signal, item.start_line, item.end_line) for _, item in bucket
        ):
            bucket.append((confidence, evidence))

    normalized_path = relative_path.replace("\\", "/")
    for rule in _PATH_RULES:
        if rule.pattern.search(normalized_path):
            add(
                rule.axis,
                rule.value,
                rule.confidence,
                InsightEvidence("path", rule.signal),
            )

    lines = content[:MAX_SCAN_CHARS].splitlines()[:MAX_SCAN_LINES]
    for rule in _CONTENT_RULES:
        if rule.languages and language not in rule.languages:
            continue
        matches = 0
        for number, line in enumerate(lines, start=1):
            if not rule.pattern.search(line):
                continue
            add(
                rule.axis,
                rule.value,
                rule.confidence,
                InsightEvidence("content", rule.signal, number, number),
            )
            matches += 1
            if matches >= MAX_EVIDENCE_PER_INSIGHT:
                break

    artifact_values = {value for axis, value in found if axis == "artifact-role"}
    if not artifact_values:
        add(
            "artifact-role",
            "source",
            0.6,
            InsightEvidence("metadata", f"language:{language}"),
        )
    if language in _DECLARATIVE_LANGUAGES:
        add(
            "paradigm",
            "declarative",
            0.9,
            InsightEvidence("metadata", f"language:{language}"),
        )
    if language in _PROCEDURAL_LANGUAGES:
        add(
            "paradigm",
            "procedural",
            0.75,
            InsightEvidence("metadata", f"language:{language}"),
        )
    if language in _DOCUMENTATION_LANGUAGES:
        add(
            "evidence-kind",
            "documentation",
            0.98,
            InsightEvidence("metadata", f"language:{language}"),
        )
    elif language in _CONFIGURATION_LANGUAGES:
        add(
            "evidence-kind",
            "configuration",
            0.94,
            InsightEvidence("metadata", f"language:{language}"),
        )
    else:
        add(
            "evidence-kind",
            "source",
            0.96,
            InsightEvidence("metadata", f"language:{language}"),
        )

    insights: list[Insight] = []
    for (axis, value), observations in sorted(found.items()):
        observations.sort(
            key=lambda item: (
                -item[0],
                item[1].origin,
                item[1].start_line or 0,
                item[1].signal,
            )
        )
        evidence = tuple(item for _, item in observations[:MAX_EVIDENCE_PER_INSIGHT])
        insight = Insight(
            axis=axis,
            value=value,
            confidence=round(max(score for score, _ in observations), 3),
            evidence=evidence,
            extractor=EXTRACTOR_NAME,
            version=ONTOLOGY_VERSION,
        )
        errors = insight_errors(insight, line_count=len(content.splitlines()))
        if errors:
            raise ValueError(f"invalid extracted insight {axis}:{value}: {', '.join(errors)}")
        insights.append(insight)
    return tuple(insights[:MAX_INSIGHTS_PER_FILE])


def insight_from_row(row: Any) -> Insight:
    return Insight(
        axis=str(row["axis"]),
        value=str(row["value"]),
        confidence=float(row["confidence"]),
        evidence=decode_evidence(str(row["evidence_json"])),
        extractor=str(row["extractor"]),
        version=str(row["version"]),
    )
