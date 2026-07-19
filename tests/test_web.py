from __future__ import annotations

import http.client
import json
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from http import HTTPStatus
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from code_brain import Brain
from code_brain.web import CodeBrainRequestHandler, GitIngestRequest, WebConfig, create_server

TOKEN = "csrf-test-token-which-is-longer-than-thirty-two-characters"


def _configuration(**overrides: object) -> WebConfig:
    values: dict[str, object] = {
        "host": "127.0.0.1",
        "port": 0,
        "max_request_bytes": 4096,
        "max_upload_bytes": 2048,
        "max_json_bytes": 1024,
    }
    values.update(overrides)
    return WebConfig(**values)  # type: ignore[arg-type]


@contextmanager
def _running_server(
    tmp_path: Path,
    *,
    config: WebConfig | None = None,
    git_ingestor: Any = None,
) -> Iterator[tuple[Brain, int]]:
    brain = Brain(tmp_path / "brain")
    server = create_server(
        brain,
        config=config or _configuration(),
        csrf_token=TOKEN,
        git_ingestor=git_ingestor,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield brain, int(server.server_address[1])
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _request(
    port: int,
    method: str,
    path: str,
    *,
    body: bytes | None = None,
    headers: Mapping[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    connection.request(method, path, body=body, headers=dict(headers or {}))
    response = connection.getresponse()
    response_body = response.read()
    response_headers = {key.lower(): value for key, value in response.getheaders()}
    status = response.status
    connection.close()
    return status, response_headers, response_body


def _json_request(
    port: int,
    method: str,
    path: str,
    *,
    body: bytes | None = None,
    headers: Mapping[str, str] | None = None,
) -> tuple[int, dict[str, str], dict[str, Any]]:
    status, response_headers, raw = _request(
        port,
        method,
        path,
        body=body,
        headers=headers,
    )
    return status, response_headers, json.loads(raw)


def _multipart(
    filename: str,
    content: bytes,
    *,
    source_name: str | None = None,
) -> tuple[bytes, str]:
    boundary = "code-brain-test-boundary"
    segments: list[bytes] = []
    if source_name is not None:
        segments.extend(
            [
                f"--{boundary}\r\n".encode(),
                b'Content-Disposition: form-data; name="name"\r\n\r\n',
                source_name.encode(),
                b"\r\n",
            ]
        )
    segments.extend(
        [
            f"--{boundary}\r\n".encode(),
            (f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n').encode(),
            b"Content-Type: text/plain; charset=utf-8\r\n\r\n",
            content,
            b"\r\n",
            f"--{boundary}--\r\n".encode(),
        ]
    )
    return b"".join(segments), f"multipart/form-data; boundary={boundary}"


def _prepare_source(brain: Brain, tmp_path: Path, *, name: str = "fixture") -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "cache.py").write_text(
        "class PrefixCache:\n    pass\n\n# prefill cache evidence\n",
        encoding="utf-8",
    )
    brain.ingest(source, name=name)


def test_server_rejects_non_loopback_bind(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="loopback"):
        create_server(Brain(tmp_path / "brain"), config=_configuration(host="0.0.0.0"))


def test_read_api_is_bounded_path_free_and_hardened(tmp_path: Path) -> None:
    with _running_server(tmp_path) as (brain, port):
        _prepare_source(brain, tmp_path)

        status, headers, stats = _json_request(port, "GET", "/api/stats")
        assert status == 200
        assert stats["data"]["sources"] == 1
        assert headers["content-security-policy"].startswith("default-src 'self'")
        assert headers["cross-origin-resource-policy"] == "same-origin"
        assert headers["x-content-type-options"] == "nosniff"
        assert "access-control-allow-origin" not in headers

        status, _, sources = _json_request(port, "GET", "/api/sources")
        assert status == 200
        assert sources["data"][0]["name"] == "fixture"
        assert "root_path" not in sources["data"][0]
        assert "uri" not in sources["data"][0]
        assert "remote_url" not in sources["data"][0]

        status, _, hits = _json_request(port, "GET", "/api/query?q=prefix+cache&limit=2")
        assert status == 200
        assert hits["data"]
        assert hits["data"][0]["citation"].startswith("fixture:cache.py:L")


def test_host_rebinding_and_cors_preflight_are_rejected(tmp_path: Path) -> None:
    with _running_server(tmp_path) as (_, port):
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        connection.putrequest("GET", "/api/stats", skip_host=True)
        connection.putheader("Host", "evil.example")
        connection.endheaders()
        response = connection.getresponse()
        payload = json.loads(response.read())
        response_headers = {key.lower(): value for key, value in response.getheaders()}
        connection.close()

        assert response.status == 421
        assert payload["error"]["code"] == "invalid_host"
        assert "access-control-allow-origin" not in response_headers

        status, headers, payload = _json_request(port, "OPTIONS", "/api/upload")
        assert status == 405
        assert payload["error"]["code"] == "method_not_allowed"
        assert "access-control-allow-origin" not in headers


def test_upload_requires_csrf_and_same_loopback_origin(tmp_path: Path) -> None:
    body, content_type = _multipart("example.py", b"answer = 42\n")
    with _running_server(tmp_path) as (_, port):
        status, _, payload = _json_request(
            port,
            "POST",
            "/api/upload",
            body=body,
            headers={"Content-Type": content_type},
        )
        assert status == 403
        assert payload["error"]["code"] == "csrf_failed"

        status, _, payload = _json_request(
            port,
            "POST",
            "/api/upload",
            body=body,
            headers={
                "Content-Type": content_type,
                "X-Code-Brain-CSRF": TOKEN,
                "Origin": "https://evil.example",
            },
        )
        assert status == 403
        assert payload["error"]["code"] == "origin_failed"


def test_valid_upload_is_sanitized_managed_and_searchable(tmp_path: Path) -> None:
    body, content_type = _multipart(
        "../../escape.py",
        b"def fusion_prefill():\n    return 'bounded upload evidence'\n",
        source_name="uploaded-pattern",
    )
    with _running_server(tmp_path) as (brain, port):
        status, _, payload = _json_request(
            port,
            "POST",
            "/api/upload",
            body=body,
            headers={
                "Content-Type": content_type,
                "X-Code-Brain-CSRF": TOKEN,
                "Origin": f"http://127.0.0.1:{port}",
            },
        )

        assert status == 201
        assert payload["data"]["filename"] == "escape.py"
        source = brain.sources()[0]
        assert source["name"] == "uploaded-pattern"
        assert source["kind"] == "upload"
        root = brain.paths.resolve_source_path(str(source["root_path"]))
        assert root.is_relative_to(brain.paths.sources / ".uploads")
        assert (root / "escape.py").read_text(encoding="utf-8").startswith("def fusion_prefill")
        assert not (tmp_path / "escape.py").exists()

        status, _, hits = _json_request(port, "GET", "/api/query?q=bounded+upload")
        assert status == 200
        assert hits["data"][0]["source"] == "uploaded-pattern"


def test_request_and_upload_content_limits_fail_closed(tmp_path: Path) -> None:
    config = _configuration(max_request_bytes=2304, max_upload_bytes=1024)
    with _running_server(tmp_path, config=config) as (_, port):
        status, _, payload = _json_request(
            port,
            "POST",
            "/api/upload",
            body=b"x" * 2305,
            headers={
                "Content-Type": "multipart/form-data; boundary=x",
                "X-Code-Brain-CSRF": TOKEN,
            },
        )
        assert status == 413
        assert payload["error"]["code"] == "request_too_large"

    oversized, content_type = _multipart("large.py", b"x" * 1025)
    with _running_server(tmp_path / "second", config=config) as (_, port):
        status, _, payload = _json_request(
            port,
            "POST",
            "/api/upload",
            body=oversized,
            headers={"Content-Type": content_type, "X-Code-Brain-CSRF": TOKEN},
        )
        assert status == 413
        assert payload["error"]["code"] == "upload_too_large"


def test_git_endpoint_accepts_only_typed_fields(tmp_path: Path) -> None:
    observed: list[GitIngestRequest] = []

    def fake_git_ingestor(brain: Brain, request: GitIngestRequest) -> Mapping[str, object]:
        del brain
        observed.append(request)
        return {"sandbox": {"backend": "test"}, "ingest": {"source_name": request.name}}

    with _running_server(tmp_path, git_ingestor=fake_git_ingestor) as (_, port):
        invalid = json.dumps(
            {
                "url": "https://example.com/repository.git",
                "destination": "repository",
                "command": "rm -rf /",
            }
        ).encode()
        status, _, payload = _json_request(
            port,
            "POST",
            "/api/ingest-git",
            body=invalid,
            headers={"Content-Type": "application/json", "X-Code-Brain-CSRF": TOKEN},
        )
        assert status == 400
        assert payload["error"]["code"] == "invalid_git_request"
        assert observed == []

        valid = json.dumps(
            {
                "url": "https://example.com/repository.git",
                "destination": "repository",
                "ref": "stable",
                "name": "reference-code",
            }
        ).encode()
        status, _, payload = _json_request(
            port,
            "POST",
            "/api/ingest-git",
            body=valid,
            headers={"Content-Type": "application/json", "X-Code-Brain-CSRF": TOKEN},
        )
        assert status == 201
        assert payload["data"]["sandbox"]["backend"] == "test"
        assert observed == [
            GitIngestRequest(
                url="https://example.com/repository.git",
                destination="repository",
                ref="stable",
                name="reference-code",
            )
        ]


def test_static_ui_uses_text_nodes_for_untrusted_results(tmp_path: Path) -> None:
    with _running_server(tmp_path) as (_, port):
        status, headers, html = _request(port, "GET", "/")
        assert status == 200
        assert headers["content-type"] == "text/html; charset=utf-8"
        assert b'<script src="/static/app.js" defer></script>' in html
        assert b"unsafe-inline" not in html

        status, _, script = _request(port, "GET", "/static/app.js")
        assert status == 200
        assert b"textContent" in script
        assert b"innerHTML" not in script
        assert b"insertAdjacentHTML" not in script
        assert b"document.write" not in script
        assert b"eval(" not in script


@pytest.mark.parametrize(
    "disconnect_error",
    [BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError],
)
@pytest.mark.parametrize("disconnect_stage", ["headers", "body"])
def test_disconnected_client_does_not_escape_response_writer(
    disconnect_error: type[OSError],
    disconnect_stage: str,
) -> None:
    handler = object.__new__(CodeBrainRequestHandler)
    handler.close_connection = False
    handler.send_response = Mock()
    handler.send_header = Mock()
    handler.end_headers = Mock()
    handler.wfile = Mock()
    if disconnect_stage == "headers":
        handler.end_headers.side_effect = disconnect_error
    else:
        handler.wfile.write.side_effect = disconnect_error

    handler._send_bytes(
        HTTPStatus.NOT_FOUND,
        b'{"ok":false}',
        "application/json; charset=utf-8",
        cache_control="no-store",
    )

    assert handler.close_connection is True
