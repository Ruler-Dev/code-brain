from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from code_brain.sandbox import (
    BackendStatus,
    BubblewrapBackend,
    ContainerBackend,
    Invocation,
    SandboxedBashWorker,
    SandboxLimits,
    SandboxUnavailable,
    _directory_size_bytes,
    _process_tree_usage,
    validate_destination,
    validate_https_git_url,
    validate_public_git_host,
    validate_ref,
)


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "ssh://git@example.com/repo.git",
        "https://user:secret@example.com/repo.git",
        "https://example.com:8443/repo.git",
        "https://example.com/repo.git?token=secret",
        "https://example.com/repo%0aevil.git\n",
    ],
)
def test_git_url_rejects_ambient_authority(url: str) -> None:
    with pytest.raises(ValueError):
        validate_https_git_url(url)


def test_validators_keep_arguments_out_of_shell_syntax() -> None:
    assert validate_https_git_url("https://github.com/example/repository.git")
    assert validate_destination("repository-v2") == "repository-v2"
    assert validate_ref("release/v1.2.3") == "release/v1.2.3"
    for destination in ("../escape", "repo;touch-pwned", "$(whoami)", "a/b"):
        with pytest.raises(ValueError):
            validate_destination(destination)
    for ref in ("../main", "--upload-pack=evil", "main..evil", "main//evil"):
        with pytest.raises(ValueError):
            validate_ref(ref)


def test_git_host_policy_rejects_private_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "code_brain.sandbox.socket.getaddrinfo",
        lambda *args, **kwargs: [(2, 1, 6, "", ("127.0.0.1", 443))],
    )
    with pytest.raises(ValueError, match="non-public"):
        validate_public_git_host("https://2130706433/repository.git")


def test_container_invocation_has_hard_isolation_and_positional_arguments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    control = tmp_path / "container-control"
    control.mkdir()
    monkeypatch.setattr("code_brain.sandbox.shutil.which", lambda _: "/trusted/docker")
    monkeypatch.setattr("code_brain.sandbox.tempfile.mkdtemp", lambda **_: str(control))
    backend = ContainerBackend("docker", "code-brain-worker:test")
    invocation = backend.invocation(
        workspace=tmp_path,
        script='printf "%s" "$1"',
        arguments=("untrusted; value",),
        network=False,
        limits=SandboxLimits(),
    )
    assert "--read-only" in invocation.argv
    assert "--cap-drop=ALL" in invocation.argv
    assert "--security-opt=no-new-privileges" in invocation.argv
    assert invocation.cleanup is not None
    assert f"--cidfile={invocation.cleanup.cidfile}" in invocation.argv
    assert invocation.cleanup.cidfile.parent == control
    assert "--network=none" in invocation.argv
    assert "--env=CODE_BRAIN_WORKSPACE=/workspace" in invocation.argv
    assert invocation.argv[0] == "/trusted/docker"
    assert invocation.argv[-1] == "untrusted; value"
    assert any('printf "%s" "$1"' in argument for argument in invocation.argv)
    command_index = invocation.argv.index("-c")
    assert invocation.argv[command_index + 2 :] == (
        "code-brain-worker",
        "untrusted; value",
    )


def test_worker_fails_closed_without_backend(tmp_path: Path) -> None:
    class MissingBackend(BubblewrapBackend):
        def status(self):  # type: ignore[no-untyped-def]
            status = super().status()
            return type(status)(self.name, False, "intentionally absent", True)

    worker = SandboxedBashWorker(tmp_path)
    worker.backends = (MissingBackend(),)
    with pytest.raises(SandboxUnavailable, match="no safe sandbox"):
        worker.clone(
            "https://github.com/example/repository.git",
            destination="repository",
        )


def test_resource_guards_count_process_tree_and_do_not_follow_symlinks(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "data").write_bytes(b"1234")
    outside = tmp_path / "outside"
    outside.write_bytes(b"x" * 10_000)
    try:
        (tree / "outside-link").symlink_to(outside)
    except OSError:
        pytest.skip("symlinks are not available to this Windows runner")
    assert _directory_size_bytes(tree, stop_after=100_000) < 10_000

    table = "10 1 100\n11 10 200\n12 11 300\n13 1 400\n"
    assert _process_tree_usage(table, 10) == (3, 600)


@pytest.mark.skipif(os.name != "posix", reason="process-group lifecycle test is POSIX-only")
def test_supervisor_kills_background_processes_after_success(tmp_path: Path) -> None:
    class TestBackend:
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
            environment = {
                "PATH": "/usr/bin:/bin",
                "CODE_BRAIN_WORKSPACE": str(workspace),
            }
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
                environment,
            )

    worker = SandboxedBashWorker(tmp_path)
    worker.backends = (TestBackend(),)
    worker._execute(
        action="lifecycle-test",
        script='(sleep 0.25; touch "$CODE_BRAIN_WORKSPACE/orphan") &',
        arguments=(),
        network=False,
        subject="lifecycle-test",
    )
    time.sleep(0.4)
    assert not (tmp_path / "orphan").exists()
