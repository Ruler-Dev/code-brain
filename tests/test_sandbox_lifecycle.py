from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest

from code_brain.sandbox import (
    BackendStatus,
    BubblewrapBackend,
    ContainerBackend,
    ContainerCleanup,
    ContainerCleanupFailed,
    Invocation,
    MacOSSandboxBackend,
    SandboxedBashWorker,
    SandboxJobFailed,
    SandboxLimits,
    _cleanup_container,
)


class NativeLifecycleBackend:
    name = "test-native"

    def status(self) -> BackendStatus:
        return BackendStatus(self.name, True, "test backend", False)

    def invocation(
        self,
        *,
        workspace: Path,
        script: str,
        arguments: tuple[str, ...],
        network: bool,
        limits: SandboxLimits,
    ) -> Invocation:
        del network, limits
        return Invocation(
            (
                "/bin/bash",
                "--noprofile",
                "--norc",
                "-euo",
                "pipefail",
                "-c",
                script,
                "test-worker",
                *arguments,
            ),
            {
                "PATH": "/usr/bin:/bin",
                "CODE_BRAIN_WORKSPACE": str(workspace),
            },
        )


def _native_worker(workspace: Path, limits: SandboxLimits) -> SandboxedBashWorker:
    worker = SandboxedBashWorker(workspace, limits=limits)
    worker.backends = (NativeLifecycleBackend(),)
    return worker


@pytest.mark.skipif(os.name != "posix", reason="process-group lifecycle test is POSIX-only")
def test_success_path_reaps_background_process_group(tmp_path: Path) -> None:
    marker = tmp_path / "success-orphan"
    worker = _native_worker(tmp_path, SandboxLimits(timeout_seconds=1))

    result = worker._execute(
        action="success-lifecycle",
        script='(sleep 0.25; touch "$CODE_BRAIN_WORKSPACE/success-orphan") &',
        arguments=(),
        network=False,
        subject="success-lifecycle",
    )

    assert result.exit_code == 0
    time.sleep(0.4)
    assert not marker.exists()


@pytest.mark.skipif(os.name != "posix", reason="process-group lifecycle test is POSIX-only")
def test_timeout_reaps_background_process_group(tmp_path: Path) -> None:
    marker = tmp_path / "timeout-orphan"
    worker = _native_worker(tmp_path, SandboxLimits(timeout_seconds=0.1))

    with pytest.raises(SandboxJobFailed, match=r"exceeded 0\.1s"):
        worker._execute(
            action="timeout-lifecycle",
            script=('(sleep 0.35; touch "$CODE_BRAIN_WORKSPACE/timeout-orphan") & wait'),
            arguments=(),
            network=False,
            subject="timeout-lifecycle",
        )

    time.sleep(0.45)
    assert not marker.exists()


@pytest.mark.skipif(os.name != "posix", reason="process-group lifecycle test is POSIX-only")
def test_output_limit_reaps_background_process_group(tmp_path: Path) -> None:
    marker = tmp_path / "output-orphan"
    worker = _native_worker(
        tmp_path,
        SandboxLimits(timeout_seconds=1, output_bytes=1024),
    )

    with pytest.raises(SandboxJobFailed, match="output limit"):
        worker._execute(
            action="output-lifecycle",
            script=(
                '(sleep 0.35; touch "$CODE_BRAIN_WORKSPACE/output-orphan") & '
                "while :; do printf '0123456789abcdef'; done"
            ),
            arguments=(),
            network=False,
            subject="output-lifecycle",
        )

    time.sleep(0.45)
    assert not marker.exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX shell fixture is required")
def test_final_disk_check_rejects_fast_overflow_and_reaps_children(tmp_path: Path) -> None:
    marker = tmp_path / "disk-orphan"
    worker = _native_worker(
        tmp_path,
        SandboxLimits(timeout_seconds=3, disk_mb=16),
    )

    with pytest.raises(SandboxJobFailed, match="disk limit"):
        worker._execute(
            action="disk-lifecycle",
            script=(
                '(sleep 0.35; touch "$CODE_BRAIN_WORKSPACE/disk-orphan") & '
                'dd if=/dev/zero of="$CODE_BRAIN_WORKSPACE/overflow" '
                "bs=1048576 count=17 >/dev/null 2>&1"
            ),
            arguments=(),
            network=False,
            subject="disk-lifecycle",
        )

    time.sleep(0.45)
    assert not marker.exists()


def test_container_cidfile_is_an_absolute_host_argv_with_spaces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "worker state"
    workspace.mkdir()
    control = tmp_path / "host control state"
    control.mkdir()
    monkeypatch.setattr("code_brain.sandbox.shutil.which", lambda _: "/trusted/docker")
    monkeypatch.setattr("code_brain.sandbox.tempfile.mkdtemp", lambda **_: str(control))

    invocation = ContainerBackend("docker", "code-brain-worker:test").invocation(
        workspace=workspace,
        script=":",
        arguments=(),
        network=False,
        limits=SandboxLimits(),
    )

    cid_arguments = [argument for argument in invocation.argv if argument.startswith("--cidfile=")]
    assert invocation.cleanup is not None
    assert cid_arguments == [f"--cidfile={invocation.cleanup.cidfile}"]
    assert invocation.cleanup.cidfile.parent == control
    assert " " in cid_arguments[0]


def test_concurrent_container_invocations_have_independent_cleanup_handles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sequence = iter((tmp_path / "control-one", tmp_path / "control-two"))

    def make_control_directory(**_: object) -> str:
        path = next(sequence)
        path.mkdir()
        return str(path)

    monkeypatch.setattr("code_brain.sandbox.shutil.which", lambda _: "/trusted/docker")
    monkeypatch.setattr("code_brain.sandbox.tempfile.mkdtemp", make_control_directory)
    backend = ContainerBackend("docker", "code-brain-worker:test")

    first = backend.invocation(
        workspace=tmp_path,
        script=":",
        arguments=(),
        network=False,
        limits=SandboxLimits(),
    )
    assert first.cleanup is not None
    first.cleanup.cidfile.write_text("a" * 64, encoding="ascii")
    second = backend.invocation(
        workspace=tmp_path,
        script=":",
        arguments=(),
        network=False,
        limits=SandboxLimits(),
    )

    assert second.cleanup is not None
    assert first.cleanup.cidfile != second.cleanup.cidfile
    assert first.cleanup.cidfile.is_file()


def test_failed_container_cleanup_preserves_recovery_handle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cidfile = tmp_path / "container.cid"
    cidfile.write_text("a" * 64, encoding="ascii")

    def fail_cleanup(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        del args, kwargs
        raise subprocess.TimeoutExpired("docker rm", 10)

    monkeypatch.setattr("code_brain.sandbox.subprocess.run", fail_cleanup)
    cleanup = ContainerCleanup("/trusted/docker", cidfile, {"PATH": "/trusted"})

    with pytest.raises(ContainerCleanupFailed, match="handle preserved"):
        _cleanup_container(cleanup)

    assert cidfile.is_file()


def test_sandbox_exec_is_explicitly_a_compatibility_boundary() -> None:
    assert MacOSSandboxBackend().status().isolation == "compatibility"
    assert BubblewrapBackend().status().isolation == "compatibility"


@pytest.mark.skipif(os.name != "posix", reason="POSIX shell fixture is required")
def test_external_cancellation_still_reaps_and_joins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class ContainerNamedNativeBackend(NativeLifecycleBackend):
        name = "docker"

    real_wait = subprocess.Popen.wait
    first_wait = True

    def interrupted_wait(process: subprocess.Popen[bytes], timeout: float | None = None) -> int:
        nonlocal first_wait
        if first_wait:
            first_wait = False
            raise KeyboardInterrupt
        return real_wait(process, timeout)

    monkeypatch.setattr("code_brain.sandbox.subprocess.Popen.wait", interrupted_wait)
    worker = SandboxedBashWorker(tmp_path, limits=SandboxLimits(timeout_seconds=2))
    worker.backends = (ContainerNamedNativeBackend(),)

    with pytest.raises(KeyboardInterrupt):
        worker._execute(
            action="cancelled-lifecycle",
            script='sleep 0.3; touch "$CODE_BRAIN_WORKSPACE/cancelled-orphan"',
            arguments=(),
            network=False,
            subject="cancelled-lifecycle",
        )

    time.sleep(0.4)
    assert not (tmp_path / "cancelled-orphan").exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX shell fixture is required")
def test_timeout_invokes_container_runtime_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, ...]] = []
    container_id = "a" * 64

    def fake_run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        del kwargs
        calls.append(tuple(argv))
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr("code_brain.sandbox.subprocess.run", fake_run)

    class ContainerLifecycleBackend(NativeLifecycleBackend):
        name = "docker"

        def invocation(
            self,
            *,
            workspace: Path,
            script: str,
            arguments: tuple[str, ...],
            network: bool,
            limits: SandboxLimits,
        ) -> Invocation:
            base = super().invocation(
                workspace=workspace,
                script=script,
                arguments=arguments,
                network=network,
                limits=limits,
            )
            cidfile = workspace / "container.cid"
            cidfile.write_text(container_id, encoding="ascii")
            return Invocation(
                base.argv,
                base.environment,
                ContainerCleanup("/trusted/docker", cidfile, {"PATH": "/trusted"}),
            )

    worker = SandboxedBashWorker(tmp_path, limits=SandboxLimits(timeout_seconds=0.1))
    worker.backends = (ContainerLifecycleBackend(),)

    with pytest.raises(SandboxJobFailed, match=r"exceeded 0\.1s"):
        worker._execute(
            action="container-timeout",
            script="sleep 1",
            arguments=(),
            network=False,
            subject="container-timeout",
        )

    assert calls == [("/trusted/docker", "rm", "--force", container_id)]
    assert not (tmp_path / "container.cid").exists()
