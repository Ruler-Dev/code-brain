from __future__ import annotations

import hashlib
import ipaddress
import json
import math
import os
import platform
import re
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
import unicodedata
import uuid
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol
from urllib.parse import urlsplit

_DESTINATION_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}\Z")
_REF_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}\Z")

_CLONE_SCRIPT = r"""
url="$1"
destination="$2"
ref="$3"
test ! -e "$CODE_BRAIN_WORKSPACE/$destination"
git -c core.hooksPath=/dev/null -c http.followRedirects=false clone \
  --no-checkout --filter=blob:none --depth=1 --single-branch \
  --branch "$ref" -- "$url" "$CODE_BRAIN_WORKSPACE/$destination"
git -C "$CODE_BRAIN_WORKSPACE/$destination" \
  -c core.hooksPath=/dev/null checkout --detach "$ref"
git -C "$CODE_BRAIN_WORKSPACE/$destination" config core.hooksPath /dev/null
""".strip()


def _safe_diagnostic(value: str) -> str:
    return "".join(
        character
        if character in {"\n", "\t"} or not unicodedata.category(character).startswith("C")
        else f"\\u{ord(character):04x}"
        for character in value
    )


class SandboxUnavailable(RuntimeError):
    """Raised when no verified isolation backend is present."""


class SandboxJobFailed(RuntimeError):
    """Raised when a sandboxed job fails, times out, or exceeds output limits."""


class ContainerCleanupFailed(SandboxJobFailed):
    """Raised when the runtime cannot confirm that a container was removed."""


@dataclass(frozen=True, slots=True)
class SandboxLimits:
    timeout_seconds: float = 120.0
    memory_mb: int = 1024
    cpu_count: float = 1.0
    process_count: int = 128
    output_bytes: int = 1_000_000
    disk_mb: int = 2048

    def __post_init__(self) -> None:
        if not 0.1 <= self.timeout_seconds <= 3600:
            raise ValueError("timeout_seconds must be between 0.1 and 3600")
        if not 64 <= self.memory_mb <= 65_536:
            raise ValueError("memory_mb must be between 64 and 65536")
        if not 0.1 <= self.cpu_count <= 64:
            raise ValueError("cpu_count must be between 0.1 and 64")
        if not 1 <= self.process_count <= 4096:
            raise ValueError("process_count must be between 1 and 4096")
        if not 1024 <= self.output_bytes <= 100_000_000:
            raise ValueError("output_bytes must be between 1024 and 100000000")
        if not 16 <= self.disk_mb <= 1_048_576:
            raise ValueError("disk_mb must be between 16 and 1048576")


@dataclass(frozen=True, slots=True)
class BackendStatus:
    name: str
    available: bool
    reason: str
    supports_network_jobs: bool
    isolation: Literal["strong", "compatibility"] = "strong"

    def as_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "available": self.available,
            "reason": self.reason,
            "supports_network_jobs": self.supports_network_jobs,
            "isolation": self.isolation,
        }


@dataclass(frozen=True, slots=True)
class Invocation:
    argv: tuple[str, ...]
    environment: dict[str, str]
    cleanup: ContainerCleanup | None = None


@dataclass(frozen=True, slots=True)
class ContainerCleanup:
    executable: str
    cidfile: Path
    environment: dict[str, str]
    control_directory: Path | None = None


@dataclass(frozen=True, slots=True)
class SandboxResult:
    backend: str
    exit_code: int
    elapsed_seconds: float
    output: str
    output_truncated: bool


class SandboxBackend(Protocol):
    name: str

    def status(self) -> BackendStatus: ...

    def invocation(
        self,
        *,
        workspace: Path,
        script: str,
        arguments: tuple[str, ...],
        network: bool,
        limits: SandboxLimits,
    ) -> Invocation: ...


def _clean_environment(
    worker_workspace: str = "/workspace", temporary_directory: str = "/tmp"
) -> dict[str, str]:
    return {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "HOME": "/nonexistent",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_TERMINAL_PROMPT": "0",
        "CODE_BRAIN_WORKSPACE": worker_workspace,
        "TMPDIR": temporary_directory,
    }


def _container_host_environment(executable: str) -> dict[str, str]:
    """Pass only runtime connectivity variables, never the full harness environment."""

    environment = {"PATH": str(Path(executable).parent)}
    allowed = (
        "DOCKER_CONTEXT",
        "DOCKER_HOST",
        "HOME",
        "SYSTEMROOT",
        "TEMP",
        "TMP",
        "USERPROFILE",
        "WINDIR",
        "XDG_RUNTIME_DIR",
    )
    for name in allowed:
        value = os.environ.get(name)
        if value:
            environment[name] = value
    return environment


def _limited_script(
    script: str,
    limits: SandboxLimits,
    *,
    virtual_memory: bool = True,
    process_limit: bool = True,
) -> str:
    """Apply Bash resource ceilings even for namespace/profile backends."""

    cpu_seconds = max(1, math.ceil(limits.timeout_seconds))
    memory_kib = limits.memory_mb * 1024
    commands = [f"ulimit -t {cpu_seconds}"]
    if virtual_memory:
        commands.append(f"ulimit -v {memory_kib}")
    if process_limit:
        commands.append(f"ulimit -u {limits.process_count}")
    commands.extend(("ulimit -n 256", script))
    return "\n".join(commands)


def _directory_size_bytes(root: Path, *, stop_after: int) -> int:
    """Measure a staging tree without following repository-controlled symlinks."""

    total = 0
    pending = [root]
    while pending and total <= stop_after:
        directory = pending.pop()
        try:
            entries = os.scandir(directory)
        except OSError:
            continue
        with entries:
            for entry in entries:
                try:
                    stat = entry.stat(follow_symlinks=False)
                    total += stat.st_size
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(Path(entry.path))
                except OSError:
                    continue
                if total > stop_after:
                    break
    return total


def _process_tree_usage(process_table: str, root_pid: int) -> tuple[int, int]:
    """Return descendant count and aggregate RSS KiB from portable `ps` rows."""

    rows: dict[int, tuple[int, int]] = {}
    for line in process_table.splitlines():
        fields = line.split()
        if len(fields) != 3:
            continue
        try:
            pid, parent, rss_kib = (int(field) for field in fields)
        except ValueError:
            continue
        rows[pid] = (parent, rss_kib)
    descendants = {root_pid}
    changed = True
    while changed:
        changed = False
        for pid, (parent, _) in rows.items():
            if pid not in descendants and parent in descendants:
                descendants.add(pid)
                changed = True
    rss_kib = sum(rows[pid][1] for pid in descendants if pid in rows)
    return len(descendants), rss_kib


def _live_process_tree_usage(root_pid: int) -> tuple[int, int] | None:
    if os.name != "posix":
        return None
    try:
        result = subprocess.run(
            ["/bin/ps", "-axo", "pid=,ppid=,rss="],
            check=False,
            capture_output=True,
            text=True,
            timeout=2,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode:
        return None
    return _process_tree_usage(result.stdout, root_pid)


def _cleanup_container(cleanup: ContainerCleanup | None) -> None:
    if cleanup is None:
        return
    try:
        container_id = cleanup.cidfile.read_text(encoding="ascii").strip()
    except FileNotFoundError:
        if cleanup.control_directory is not None:
            with suppress(OSError):
                cleanup.control_directory.rmdir()
        return
    except (OSError, UnicodeError) as error:
        raise ContainerCleanupFailed(
            f"container cleanup handle is unreadable and was preserved at {cleanup.cidfile}"
        ) from error
    if not re.fullmatch(r"[0-9a-f]{12,64}", container_id):
        raise ContainerCleanupFailed(
            f"container cleanup handle is invalid and was preserved at {cleanup.cidfile}"
        )

    runtime_arguments = {
        "env": cleanup.environment,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "check": False,
        "timeout": 10,
    }
    try:
        removal = subprocess.run(
            [cleanup.executable, "rm", "--force", container_id],
            **runtime_arguments,
        )
        removed = removal.returncode == 0
        if not removed:
            inspection = subprocess.run(
                [cleanup.executable, "container", "inspect", container_id],
                **runtime_arguments,
            )
            if inspection.returncode == 0:
                raise ContainerCleanupFailed(
                    f"container is still present; cleanup handle preserved at {cleanup.cidfile}"
                )
            runtime = subprocess.run(
                [cleanup.executable, "version", "--format", "{{.Server.Version}}"],
                **runtime_arguments,
            )
            if runtime.returncode != 0:
                raise ContainerCleanupFailed(
                    "container absence could not be verified; "
                    f"cleanup handle preserved at {cleanup.cidfile}"
                )
    except ContainerCleanupFailed:
        raise
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ContainerCleanupFailed(
            f"container cleanup could not complete; handle preserved at {cleanup.cidfile}"
        ) from error

    with suppress(OSError):
        cleanup.cidfile.unlink()
    if cleanup.control_directory is not None:
        with suppress(OSError):
            cleanup.control_directory.rmdir()


class ContainerBackend:
    def __init__(self, executable: str, image: str):
        self.executable = executable
        self.image = image
        self.name = executable

    def status(self) -> BackendStatus:
        binary = shutil.which(self.executable)
        if binary is None:
            return BackendStatus(self.name, False, f"{self.executable} is not installed", True)
        try:
            runtime = subprocess.run(
                [binary, "version", "--format", "{{.Server.Version}}"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=5,
            )
            if runtime.returncode:
                return BackendStatus(
                    self.name,
                    False,
                    f"{self.executable} runtime/daemon is not available",
                    True,
                )
            probe = subprocess.run(
                [binary, "image", "inspect", self.image],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=5,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            return BackendStatus(self.name, False, f"runtime probe failed: {error}", True)
        if probe.returncode:
            return BackendStatus(
                self.name,
                False,
                f"sandbox image {self.image!r} is not built; run worker-build",
                True,
            )
        return BackendStatus(self.name, True, "runtime and sandbox image available", True)

    def invocation(
        self,
        *,
        workspace: Path,
        script: str,
        arguments: tuple[str, ...],
        network: bool,
        limits: SandboxLimits,
    ) -> Invocation:
        executable = shutil.which(self.executable) or self.executable
        mount = f"type=bind,src={workspace},dst=/workspace"
        user = f"{os.getuid()}:{os.getgid()}" if hasattr(os, "getuid") else "65532:65532"
        control_directory = Path(tempfile.mkdtemp(prefix="code-brain-container-control-")).resolve()
        if os.name == "posix":
            control_directory.chmod(0o700)
        cidfile = control_directory / f"{uuid.uuid4().hex}.cid"
        argv = (
            executable,
            "run",
            "--rm",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            f"--cidfile={cidfile}",
            f"--user={user}",
            f"--pids-limit={limits.process_count}",
            f"--memory={limits.memory_mb}m",
            f"--cpus={limits.cpu_count}",
            "--network=bridge" if network else "--network=none",
            "--tmpfs=/tmp:rw,noexec,nosuid,size=64m",
            f"--mount={mount}",
            "--workdir=/workspace",
            "--env=HOME=/nonexistent",
            "--env=GIT_CONFIG_NOSYSTEM=1",
            "--env=GIT_CONFIG_GLOBAL=/dev/null",
            "--env=GIT_TERMINAL_PROMPT=0",
            "--env=CODE_BRAIN_WORKSPACE=/workspace",
            "--env=TMPDIR=/tmp",
            "--env=LANG=C.UTF-8",
            "--env=LC_ALL=C.UTF-8",
            self.image,
            "/bin/bash",
            "--noprofile",
            "--norc",
            "-euo",
            "pipefail",
            "-c",
            _limited_script(script, limits),
            "code-brain-worker",
            *arguments,
        )
        host_environment = _container_host_environment(executable)
        return Invocation(
            argv,
            host_environment,
            ContainerCleanup(executable, cidfile, host_environment, control_directory),
        )


class BubblewrapBackend:
    name = "bubblewrap"

    def status(self) -> BackendStatus:
        if platform.system() != "Linux":
            return BackendStatus(
                self.name, False, "bubblewrap is Linux-only", True, "compatibility"
            )
        if shutil.which("bwrap") is None:
            return BackendStatus(self.name, False, "bwrap is not installed", True, "compatibility")
        if shutil.which("bash") is None or shutil.which("git") is None:
            return BackendStatus(
                self.name, False, "bash and git are required", True, "compatibility"
            )
        return BackendStatus(
            self.name,
            True,
            "bwrap, bash, and git available (namespace compatibility backend)",
            True,
            "compatibility",
        )

    def invocation(
        self,
        *,
        workspace: Path,
        script: str,
        arguments: tuple[str, ...],
        network: bool,
        limits: SandboxLimits,
    ) -> Invocation:
        argv: list[str] = [
            "bwrap",
            "--die-with-parent",
            "--new-session",
            "--unshare-all",
        ]
        if network:
            argv.append("--share-net")
        for system_path in ("/usr", "/bin", "/lib", "/lib64"):
            path = Path(system_path)
            if path.is_symlink():
                argv.extend(("--symlink", os.readlink(path), system_path))
            elif path.exists():
                argv.extend(("--ro-bind", system_path, system_path))
        for certificate_path in (
            "/etc/ssl",
            "/etc/resolv.conf",
            "/etc/hosts",
            "/etc/nsswitch.conf",
            "/etc/gai.conf",
        ):
            if Path(certificate_path).exists():
                argv.extend(("--ro-bind", certificate_path, certificate_path))
        argv.extend(
            (
                "--proc",
                "/proc",
                "--dev",
                "/dev",
                "--tmpfs",
                "/tmp",
                "--bind",
                str(workspace),
                "/workspace",
                "--chdir",
                "/workspace",
                "/bin/bash",
                "--noprofile",
                "--norc",
                "-euo",
                "pipefail",
                "-c",
                _limited_script(script, limits, process_limit=False),
                "code-brain-worker",
                *arguments,
            )
        )
        return Invocation(tuple(argv), _clean_environment())


class MacOSSandboxBackend:
    name = "sandbox-exec"

    def status(self) -> BackendStatus:
        if platform.system() != "Darwin":
            return BackendStatus(
                self.name, False, "sandbox-exec is macOS-only", True, "compatibility"
            )
        if shutil.which("sandbox-exec") is None:
            return BackendStatus(
                self.name, False, "sandbox-exec is not available", True, "compatibility"
            )
        if shutil.which("bash") is None or shutil.which("git") is None:
            return BackendStatus(
                self.name, False, "bash and git are required", True, "compatibility"
            )
        return BackendStatus(
            self.name,
            True,
            "sandbox-exec is available (compatibility backend; containers are preferred)",
            True,
            "compatibility",
        )

    @staticmethod
    def _quoted_profile_path(path: Path) -> str:
        return str(path).replace("\\", "\\\\").replace('"', '\\"')

    @staticmethod
    def _environment(workspace: Path) -> dict[str, str]:
        environment = _clean_environment(str(workspace), str(workspace / ".tmp"))
        developer_git = Path("/Library/Developer/CommandLineTools/usr/bin/git")
        if developer_git.is_file():
            environment["PATH"] = "/Library/Developer/CommandLineTools/usr/bin:/usr/bin:/bin"
        return environment

    def invocation(
        self,
        *,
        workspace: Path,
        script: str,
        arguments: tuple[str, ...],
        network: bool,
        limits: SandboxLimits,
    ) -> Invocation:
        escaped_workspace = self._quoted_profile_path(workspace)
        rules = [
            "(version 1)",
            "(deny default)",
            "(allow process-exec)",
            "(allow process-fork)",
            "(allow sysctl-read)",
            "(allow mach-lookup)",
            "(allow file-read*)",
            '(deny file-read* (subpath "/Users") (subpath "/Volumes") '
            '(subpath "/Network") (subpath "/private/var/folders") '
            '(subpath "/private/var/root"))',
            f'(allow file-read* (subpath "{escaped_workspace}"))',
            f'(allow file-write* (subpath "{escaped_workspace}") (literal "/dev/null"))',
        ]
        if network:
            rules.append("(allow network-outbound)")
        profile = " ".join(rules)
        argv = (
            "sandbox-exec",
            "-p",
            profile,
            "/bin/bash",
            "--noprofile",
            "--norc",
            "-euo",
            "pipefail",
            "-c",
            _limited_script(
                script,
                limits,
                virtual_memory=False,
                process_limit=False,
            ),
            "code-brain-worker",
            *arguments,
        )
        return Invocation(argv, self._environment(workspace))


def validate_https_git_url(url: str) -> str:
    if any(character.isspace() or ord(character) < 32 for character in url):
        raise ValueError("repository URL must not contain whitespace or control characters")
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("repository URL must use https and include a host")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("repository URL must not contain credentials, a query, or a fragment")
    if parsed.port not in (None, 443):
        raise ValueError("repository URL may only use the default HTTPS port")
    if not parsed.path or parsed.path == "/":
        raise ValueError("repository URL must include a repository path")
    return url


def validate_public_git_host(url: str) -> None:
    hostname = urlsplit(url).hostname
    if hostname is None:
        raise ValueError("repository URL must include a host")
    if hostname.lower() == "localhost" or hostname.lower().endswith(".localhost"):
        raise ValueError("repository host must not resolve to a local address")
    try:
        addresses = socket.getaddrinfo(hostname, 443, type=socket.SOCK_STREAM)
    except socket.gaierror as error:
        raise ValueError(f"repository host could not be resolved: {hostname}") from error
    if not addresses:
        raise ValueError(f"repository host could not be resolved: {hostname}")
    for address in addresses:
        literal = str(address[4][0]).split("%", maxsplit=1)[0]
        if not ipaddress.ip_address(literal).is_global:
            raise ValueError("repository host resolves to a non-public address")


def validate_destination(destination: str) -> str:
    if not _DESTINATION_PATTERN.fullmatch(destination) or destination in {".", ".."}:
        raise ValueError("destination must be a simple 1-80 character directory name")
    return destination


def validate_ref(ref: str) -> str:
    if (
        not _REF_PATTERN.fullmatch(ref)
        or ".." in ref
        or "//" in ref
        or ref.endswith("/")
        or ref.startswith("-")
    ):
        raise ValueError("invalid Git ref")
    return ref


def default_backends(image: str) -> tuple[SandboxBackend, ...]:
    return (
        ContainerBackend("docker", image),
        ContainerBackend("podman", image),
        BubblewrapBackend(),
        MacOSSandboxBackend(),
    )


class SandboxedBashWorker:
    """Inner harness exposing typed jobs, never arbitrary shell execution."""

    def __init__(
        self,
        workspace: str | Path,
        *,
        image: str = "code-brain-worker:0.1.0",
        backend: str | None = None,
        limits: SandboxLimits | None = None,
    ):
        self.workspace = Path(workspace).expanduser().resolve()
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.image = image
        self.backend_name = backend
        self.limits = limits or SandboxLimits()
        self.backends = default_backends(image)

    def statuses(self) -> tuple[BackendStatus, ...]:
        return tuple(item.status() for item in self.backends)

    def _select_backend(self) -> SandboxBackend:
        statuses = {item.name: item.status() for item in self.backends}
        if self.backend_name:
            for item in self.backends:
                if item.name == self.backend_name:
                    status = statuses[item.name]
                    if not status.available:
                        raise SandboxUnavailable(f"{item.name}: {status.reason}")
                    return item
            raise SandboxUnavailable(f"unknown sandbox backend: {self.backend_name}")
        for item in self.backends:
            if statuses[item.name].available:
                return item
        reasons = "; ".join(f"{name}: {status.reason}" for name, status in statuses.items())
        raise SandboxUnavailable(f"no safe sandbox backend is available ({reasons})")

    def _audit(
        self, *, action: str, backend: str, subject: str, result: str, elapsed: float
    ) -> None:
        entry = {
            "event_id": uuid.uuid4().hex,
            "timestamp_unix": time.time(),
            "action": action,
            "backend": backend,
            "subject_sha256": hashlib.sha256(subject.encode()).hexdigest(),
            "result": result,
            "elapsed_seconds": round(elapsed, 6),
        }
        audit_path = self.workspace / ".code-brain-worker-audit.jsonl"
        with audit_path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, sort_keys=True, separators=(",", ":")) + "\n")
        if os.name == "posix":
            audit_path.chmod(0o600)

    def _execute(
        self,
        *,
        action: str,
        script: str,
        arguments: tuple[str, ...],
        network: bool,
        subject: str,
        workspace: Path | None = None,
    ) -> SandboxResult:
        backend = self._select_backend()
        job_workspace = (workspace or self.workspace).resolve()
        (job_workspace / ".tmp").mkdir(parents=True, exist_ok=True)
        invocation = backend.invocation(
            workspace=job_workspace,
            script=script,
            arguments=arguments,
            network=network,
            limits=self.limits,
        )
        started = time.perf_counter()
        try:
            process = subprocess.Popen(
                invocation.argv,
                cwd=job_workspace,
                env=invocation.environment,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                start_new_session=os.name == "posix",
            )
        except BaseException as launch_error:
            try:
                _cleanup_container(invocation.cleanup)
            except ContainerCleanupFailed as cleanup_error:
                self._audit(
                    action=action,
                    backend=backend.name,
                    subject=subject,
                    result="launch+cleanup-failed",
                    elapsed=time.perf_counter() - started,
                )
                raise cleanup_error from launch_error
            raise
        output = bytearray()
        overflow = threading.Event()
        resource_violation: list[str] = []
        stop_guard = threading.Event()

        def terminate_tree() -> None:
            if os.name == "posix":
                with suppress(OSError, ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
            if process.poll() is None:
                with suppress(OSError):
                    process.kill()

        def consume() -> None:
            assert process.stdout is not None
            while block := process.stdout.read(8192):
                remaining = self.limits.output_bytes - len(output)
                if remaining > 0:
                    output.extend(block[:remaining])
                if len(block) > remaining:
                    overflow.set()
                    terminate_tree()
                    break

        def guard_resources() -> None:
            disk_limit = self.limits.disk_mb * 1024 * 1024
            native_processes = backend.name not in {"docker", "podman"}
            while not stop_guard.wait(0.1):
                if _directory_size_bytes(job_workspace, stop_after=disk_limit) > disk_limit:
                    resource_violation.append("disk")
                    terminate_tree()
                    return
                if not native_processes:
                    continue
                usage = _live_process_tree_usage(process.pid)
                if usage is None:
                    continue
                process_count, rss_kib = usage
                if process_count > self.limits.process_count:
                    resource_violation.append("process-count")
                    terminate_tree()
                    return
                if rss_kib > self.limits.memory_mb * 1024:
                    resource_violation.append("memory")
                    terminate_tree()
                    return

        reader = threading.Thread(target=consume, name="code-brain-output-guard", daemon=True)
        resource_guard = threading.Thread(
            target=guard_resources,
            name="code-brain-resource-guard",
            daemon=True,
        )
        reader_started = False
        resource_guard_started = False
        exit_code: int | None = None
        wait_error: BaseException | None = None
        cleanup_error: ContainerCleanupFailed | None = None
        try:
            reader.start()
            reader_started = True
            resource_guard.start()
            resource_guard_started = True
            try:
                exit_code = process.wait(timeout=self.limits.timeout_seconds)
            except subprocess.TimeoutExpired as error:
                wait_error = error
            except BaseException as error:
                wait_error = error
        finally:
            stop_guard.set()
            terminate_tree()
            try:
                _cleanup_container(invocation.cleanup)
            except ContainerCleanupFailed as error:
                cleanup_error = error
            if process.poll() is None:
                with suppress(OSError, subprocess.TimeoutExpired):
                    process.wait(timeout=2)
            if process.poll() is None:
                with suppress(OSError):
                    process.kill()
                with suppress(OSError, subprocess.TimeoutExpired):
                    process.wait(timeout=2)
            if reader_started:
                reader.join(timeout=2)
            if resource_guard_started:
                resource_guard.join(timeout=2)

        elapsed = time.perf_counter() - started
        decoded = output.decode("utf-8", errors="replace")
        if cleanup_error is not None:
            if isinstance(wait_error, subprocess.TimeoutExpired):
                cleanup_result = "timeout+cleanup-failed"
            elif wait_error is not None:
                cleanup_result = "cancelled+cleanup-failed"
            else:
                cleanup_result = "cleanup-failed"
            self._audit(
                action=action,
                backend=backend.name,
                subject=subject,
                result=cleanup_result,
                elapsed=elapsed,
            )
            if wait_error is not None and not isinstance(wait_error, subprocess.TimeoutExpired):
                wait_error.add_note(str(cleanup_error))
                raise wait_error
            raise cleanup_error from wait_error

        if isinstance(wait_error, subprocess.TimeoutExpired):
            elapsed = time.perf_counter() - started
            self._audit(
                action=action,
                backend=backend.name,
                subject=subject,
                result="timeout",
                elapsed=elapsed,
            )
            raise SandboxJobFailed(
                f"sandboxed {action} exceeded {self.limits.timeout_seconds:.1f}s"
            ) from wait_error
        if wait_error is not None:
            self._audit(
                action=action,
                backend=backend.name,
                subject=subject,
                result="cancelled",
                elapsed=elapsed,
            )
            raise wait_error

        assert exit_code is not None
        result_name = "failed"
        disk_limit = self.limits.disk_mb * 1024 * 1024
        if (
            not resource_violation
            and _directory_size_bytes(job_workspace, stop_after=disk_limit) > disk_limit
        ):
            resource_violation.append("disk")
        if resource_violation:
            result_name = f"resource-limit:{resource_violation[0]}"
            self._audit(
                action=action,
                backend=backend.name,
                subject=subject,
                result=result_name,
                elapsed=elapsed,
            )
            raise SandboxJobFailed(f"sandboxed {action} exceeded its {resource_violation[0]} limit")
        if overflow.is_set():
            result_name = "output-limit"
            self._audit(
                action=action,
                backend=backend.name,
                subject=subject,
                result=result_name,
                elapsed=elapsed,
            )
            raise SandboxJobFailed(
                f"sandboxed {action} exceeded the {self.limits.output_bytes}-byte output limit"
            )
        if exit_code:
            self._audit(
                action=action,
                backend=backend.name,
                subject=subject,
                result=result_name,
                elapsed=elapsed,
            )
            diagnostic = _safe_diagnostic(decoded[-2000:])
            raise SandboxJobFailed(f"sandboxed {action} exited with {exit_code}: {diagnostic}")
        self._audit(
            action=action,
            backend=backend.name,
            subject=subject,
            result="ok",
            elapsed=elapsed,
        )
        return SandboxResult(backend.name, exit_code, elapsed, decoded, False)

    def clone(self, url: str, *, destination: str, ref: str = "main") -> tuple[Path, SandboxResult]:
        """Clone one HTTPS repository with hooks disabled inside the inner harness."""

        url = validate_https_git_url(url)
        validate_public_git_host(url)
        destination = validate_destination(destination)
        ref = validate_ref(ref)
        target = (self.workspace / destination).resolve()
        if target.parent != self.workspace:
            raise ValueError("destination escapes the sandbox workspace")
        if target.exists():
            raise FileExistsError(target)
        with tempfile.TemporaryDirectory(
            prefix="code-brain-worker-",
            dir="/private/tmp" if platform.system() == "Darwin" else None,
        ) as temporary:
            staging = Path(temporary).resolve()
            result = self._execute(
                action="git-clone",
                script=_CLONE_SCRIPT,
                arguments=(url, destination, ref),
                network=True,
                subject=url,
                workspace=staging,
            )
            staged_target = staging / destination
            if not staged_target.is_dir():
                raise SandboxJobFailed("clone reported success but did not create the repository")
            shutil.move(str(staged_target), target)
        return target, result
