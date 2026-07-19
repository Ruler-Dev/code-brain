from __future__ import annotations

import argparse
import hmac
import ipaddress
import json
import os
import re
import secrets
import socket
import tempfile
import threading
import unicodedata
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from email import policy
from email.parser import BytesParser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from socketserver import TCPServer
from urllib.parse import parse_qs, urlsplit

from .brain import Brain
from .git_ingest import ingest_git
from .sandbox import SandboxJobFailed, SandboxUnavailable

_STATIC_ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/static/app.css": ("app.css", "text/css; charset=utf-8"),
    "/static/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/static/logo.svg": ("logo.svg", "image/svg+xml"),
}
_SAFE_FILENAME = re.compile(r"[^A-Za-z0-9._-]+")
_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{number}" for number in range(1, 10)),
    *(f"LPT{number}" for number in range(1, 10)),
}


class WebRequestError(RuntimeError):
    def __init__(self, status: HTTPStatus, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class GitIngestRequest:
    url: str
    destination: str
    ref: str = "main"
    name: str | None = None


GitIngestor = Callable[[Brain, GitIngestRequest], Mapping[str, object]]


@dataclass(frozen=True, slots=True)
class WebConfig:
    host: str = "127.0.0.1"
    port: int = 8765
    max_request_bytes: int = 2_200_000
    max_upload_bytes: int = 2_000_000
    max_json_bytes: int = 16_384
    max_query_chars: int = 500
    max_result_chars: int = 20_000
    request_timeout_seconds: float = 10.0

    def __post_init__(self) -> None:
        if not 0 <= self.port <= 65_535:
            raise ValueError("port must be between 0 and 65535")
        if self.max_upload_bytes < 1:
            raise ValueError("max_upload_bytes must be positive")
        if self.max_request_bytes < self.max_upload_bytes + 1024:
            raise ValueError("max_request_bytes must leave room for multipart framing")
        if not 128 <= self.max_json_bytes <= self.max_request_bytes:
            raise ValueError("max_json_bytes must be between 128 and max_request_bytes")
        if not 1 <= self.max_query_chars <= 10_000:
            raise ValueError("max_query_chars must be between 1 and 10000")
        if not 1 <= self.max_result_chars <= 1_000_000:
            raise ValueError("max_result_chars must be between 1 and 1000000")
        if not 0.5 <= self.request_timeout_seconds <= 120:
            raise ValueError("request_timeout_seconds must be between 0.5 and 120")


def _is_loopback_host(host: str) -> bool:
    normalized = host.strip().strip("[]").lower()
    if normalized == "localhost":
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def _safe_filename(value: str) -> str:
    leaf = value.replace("\\", "/").rsplit("/", maxsplit=1)[-1]
    normalized = unicodedata.normalize("NFKC", leaf)
    if any(unicodedata.category(character).startswith("C") for character in normalized):
        raise WebRequestError(HTTPStatus.BAD_REQUEST, "invalid_filename", "Invalid filename.")
    normalized = _SAFE_FILENAME.sub("-", normalized).strip(". -")
    if not normalized:
        normalized = "upload.txt"
    stem = normalized.split(".", maxsplit=1)[0].upper()
    if stem in _WINDOWS_RESERVED_NAMES:
        normalized = f"_{normalized}"
    if len(normalized) > 120:
        suffix = Path(normalized).suffix[:20]
        normalized = f"{Path(normalized).stem[: 120 - len(suffix)]}{suffix}"
    return normalized


def _default_git_ingestor(brain: Brain, request: GitIngestRequest) -> Mapping[str, object]:
    report, result = ingest_git(
        brain,
        url=request.url,
        destination=request.destination,
        ref=request.ref,
        name=request.name,
    )
    return {
        "ingest": report.as_dict(),
        "sandbox": {
            "backend": result.backend,
            "elapsed_seconds": result.elapsed_seconds,
        },
    }


class CodeBrainWebApplication:
    def __init__(
        self,
        brain: Brain,
        *,
        config: WebConfig,
        csrf_token: str | None = None,
        git_ingestor: GitIngestor | None = None,
    ):
        token = csrf_token or secrets.token_urlsafe(32)
        if len(token) < 32:
            raise ValueError("csrf_token must contain at least 32 characters")
        self.brain = brain
        self.config = config
        self.csrf_token = token
        self.git_ingestor = git_ingestor or _default_git_ingestor
        self.mutation_lock = threading.Lock()

    def public_sources(self) -> list[dict[str, object]]:
        keys = (
            "id",
            "name",
            "kind",
            "revision",
            "manifest_hash",
            "git_ref",
            "git_commit",
            "created_at",
            "updated_at",
        )
        return [{key: source.get(key) for key in keys} for source in self.brain.sources()]

    def ingest_upload(
        self, *, filename: str, content: bytes, source_name: str | None
    ) -> dict[str, object]:
        if not content:
            raise WebRequestError(HTTPStatus.BAD_REQUEST, "empty_upload", "The upload is empty.")
        if len(content) > self.config.max_upload_bytes:
            raise WebRequestError(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                "upload_too_large",
                "The uploaded file exceeds the configured limit.",
            )
        if b"\0" in content[:8192]:
            raise WebRequestError(
                HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                "binary_upload",
                "Only UTF-8 text files can be uploaded.",
            )
        try:
            content.decode("utf-8")
        except UnicodeDecodeError as error:
            raise WebRequestError(
                HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                "non_utf8_upload",
                "Only UTF-8 text files can be uploaded.",
            ) from error

        safe_name = _safe_filename(filename)
        upload_id = uuid.uuid4().hex
        staging_parent = self.brain.paths.work / "web-uploads"
        staging_parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        upload_directory = staging_parent / upload_id
        upload_directory.mkdir(mode=0o700)
        if os.name == "posix":
            staging_parent.chmod(0o700)
            upload_directory.chmod(0o700)
        destination = upload_directory / safe_name
        handle, temporary = tempfile.mkstemp(prefix=".upload-", dir=upload_directory)
        try:
            with os.fdopen(handle, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, destination)
            if os.name == "posix":
                destination.chmod(0o600)
            name = (
                source_name.strip() if source_name and source_name.strip() else Path(safe_name).stem
            )
            report = self.brain.ingest_file(
                destination,
                name=name,
                relative_path=safe_name,
                max_file_bytes=self.config.max_upload_bytes,
            )
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
            if destination.exists():
                destination.unlink()
            upload_directory.rmdir()
        return {
            "upload_id": upload_id,
            "filename": safe_name,
            "ingest": report.as_dict(),
        }


class CodeBrainHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        application: CodeBrainWebApplication,
        handler_class: type[BaseHTTPRequestHandler],
    ):
        self.application = application
        super().__init__(server_address, handler_class)

    def server_bind(self) -> None:
        # HTTPServer performs an unnecessary reverse-DNS lookup here. Besides delaying
        # startup on offline hosts, DNS must not participate in this loopback trust boundary.
        TCPServer.server_bind(self)
        self.server_name = str(self.server_address[0])
        self.server_port = int(self.server_address[1])


class CodeBrainIPv6HTTPServer(CodeBrainHTTPServer):
    address_family = socket.AF_INET6


class CodeBrainRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "CodeBrainWeb"
    sys_version = ""

    @property
    def application(self) -> CodeBrainWebApplication:
        server = self.server
        assert isinstance(server, CodeBrainHTTPServer)
        return server.application

    def setup(self) -> None:
        super().setup()
        self.connection.settimeout(self.application.config.request_timeout_seconds)

    def log_message(self, format: str, *args: object) -> None:
        del format, args

    def version_string(self) -> str:
        return self.server_version

    def do_GET(self) -> None:
        self._dispatch(self._handle_get)

    def do_POST(self) -> None:
        self._dispatch(self._handle_post)

    def do_OPTIONS(self) -> None:
        self._dispatch(
            lambda: self._raise(
                HTTPStatus.METHOD_NOT_ALLOWED,
                "method_not_allowed",
                "CORS preflight is not supported.",
            )
        )

    def _dispatch(self, operation: Callable[[], None]) -> None:
        try:
            if len(self.path) > 4096:
                self._raise(HTTPStatus.REQUEST_URI_TOO_LONG, "uri_too_long", "URI is too long.")
            if not self._valid_host_header():
                self._raise(HTTPStatus.MISDIRECTED_REQUEST, "invalid_host", "Invalid Host header.")
            operation()
        except WebRequestError as error:
            self._send_error(error.status, error.code, error.message)
        except FileExistsError:
            self._send_error(
                HTTPStatus.CONFLICT, "already_exists", "The destination already exists."
            )
        except SandboxUnavailable:
            self._send_error(
                HTTPStatus.SERVICE_UNAVAILABLE,
                "sandbox_unavailable",
                "No approved sandbox backend is available.",
            )
        except SandboxJobFailed:
            self._send_error(
                HTTPStatus.BAD_GATEWAY,
                "sandbox_job_failed",
                "The sandboxed Git ingestion job failed.",
            )
        except ValueError as error:
            message = " ".join(str(error).split())[:240] or "Invalid request."
            self._send_error(HTTPStatus.BAD_REQUEST, "invalid_request", message)
        except (ConnectionError, TimeoutError):
            self.close_connection = True
        except Exception as error:  # pragma: no cover - defensive HTTP boundary
            self.log_error("request failed: %s", type(error).__name__)
            self._send_error(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                "internal_error",
                "The request could not be completed.",
            )

    def _handle_get(self) -> None:
        parsed = urlsplit(self.path)
        if parsed.path in _STATIC_ASSETS:
            filename, content_type = _STATIC_ASSETS[parsed.path]
            body = resources.files("code_brain").joinpath("static", filename).read_bytes()
            cache = "public, max-age=3600" if parsed.path.startswith("/static/") else "no-store"
            self._send_bytes(HTTPStatus.OK, body, content_type, cache_control=cache)
            return
        if parsed.path == "/api/session":
            self._send_json(
                HTTPStatus.OK,
                {
                    "csrf_token": self.application.csrf_token,
                    "limits": {
                        "max_request_bytes": self.application.config.max_request_bytes,
                        "max_upload_bytes": self.application.config.max_upload_bytes,
                        "max_query_chars": self.application.config.max_query_chars,
                        "max_result_chars": self.application.config.max_result_chars,
                    },
                },
            )
            return
        if parsed.path == "/api/stats":
            self._send_json(HTTPStatus.OK, self.application.brain.stats())
            return
        if parsed.path == "/api/sources":
            self._send_json(HTTPStatus.OK, self.application.public_sources())
            return
        if parsed.path == "/api/query":
            self._handle_query(parsed.query)
            return
        self._raise(HTTPStatus.NOT_FOUND, "not_found", "Route not found.")

    def _handle_query(self, query_string: str) -> None:
        if len(query_string) > 2048:
            self._raise(HTTPStatus.REQUEST_URI_TOO_LONG, "query_too_long", "Query is too long.")
        try:
            parameters = parse_qs(
                query_string,
                keep_blank_values=True,
                strict_parsing=False,
                max_num_fields=12,
            )
        except ValueError as error:
            raise WebRequestError(
                HTTPStatus.BAD_REQUEST, "invalid_query", "Invalid query parameters."
            ) from error
        allowed = {"q", "source", "language", "sector", "facet", "limit", "max_chars"}
        if set(parameters) - allowed or any(len(values) != 1 for values in parameters.values()):
            self._raise(HTTPStatus.BAD_REQUEST, "invalid_query", "Invalid query parameters.")

        text = parameters.get("q", [""])[0].strip()
        if not text or len(text) > self.application.config.max_query_chars:
            self._raise(
                HTTPStatus.BAD_REQUEST,
                "invalid_query",
                "Query text is empty or exceeds the configured limit.",
            )
        limit = self._bounded_integer(parameters.get("limit", ["8"])[0], minimum=1, maximum=20)
        max_chars = self._bounded_integer(
            parameters.get("max_chars", ["12000"])[0],
            minimum=1,
            maximum=self.application.config.max_result_chars,
        )
        hits = self.application.brain.query(
            text,
            source=self._optional_parameter(parameters, "source"),
            language=self._optional_parameter(parameters, "language"),
            sector=self._optional_parameter(parameters, "sector"),
            facet=self._optional_parameter(parameters, "facet"),
            limit=limit,
            max_chars=max_chars,
        )
        self._send_json(HTTPStatus.OK, [hit.as_dict() for hit in hits])

    def _handle_post(self) -> None:
        self._require_mutation_authority()
        path = urlsplit(self.path).path
        if path == "/api/upload":
            body = self._read_body(self.application.config.max_request_bytes)
            filename, content, source_name = self._parse_upload(body)
            with self.application.mutation_lock:
                result = self.application.ingest_upload(
                    filename=filename,
                    content=content,
                    source_name=source_name,
                )
            self._send_json(HTTPStatus.CREATED, result)
            return
        if path == "/api/ingest-git":
            body = self._read_body(self.application.config.max_json_bytes)
            request = self._parse_git_request(body)
            with self.application.mutation_lock:
                result = dict(self.application.git_ingestor(self.application.brain, request))
            self._send_json(HTTPStatus.CREATED, result)
            return
        self._raise(HTTPStatus.NOT_FOUND, "not_found", "Route not found.")

    def _parse_upload(self, body: bytes) -> tuple[str, bytes, str | None]:
        content_type = self.headers.get("Content-Type", "")
        if len(content_type) > 512 or not content_type.lower().startswith("multipart/form-data;"):
            self._raise(
                HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                "invalid_content_type",
                "Upload requests must use multipart/form-data.",
            )
        try:
            encoded_type = content_type.encode("ascii")
        except UnicodeEncodeError as error:
            raise WebRequestError(
                HTTPStatus.BAD_REQUEST, "invalid_content_type", "Invalid multipart content type."
            ) from error
        message = BytesParser(policy=policy.default).parsebytes(
            b"Content-Type: " + encoded_type + b"\r\nMIME-Version: 1.0\r\n\r\n" + body
        )
        if not message.is_multipart():
            self._raise(HTTPStatus.BAD_REQUEST, "invalid_multipart", "Invalid multipart body.")

        filename: str | None = None
        content: bytes | None = None
        source_name: str | None = None
        for part in message.iter_parts():
            if part.is_multipart() or part.get_content_disposition() != "form-data":
                self._raise(HTTPStatus.BAD_REQUEST, "invalid_multipart", "Invalid multipart part.")
            field = part.get_param("name", header="content-disposition")
            payload = part.get_payload(decode=True)
            if not isinstance(field, str) or payload is None:
                self._raise(HTTPStatus.BAD_REQUEST, "invalid_multipart", "Invalid multipart part.")
            if field == "file":
                if content is not None or part.get_filename() is None:
                    self._raise(
                        HTTPStatus.BAD_REQUEST,
                        "invalid_upload",
                        "Exactly one file must be supplied.",
                    )
                filename = str(part.get_filename())
                content = payload
            elif field == "name":
                if source_name is not None or len(payload) > 1024:
                    self._raise(HTTPStatus.BAD_REQUEST, "invalid_upload", "Invalid source name.")
                try:
                    source_name = payload.decode(part.get_content_charset() or "utf-8")
                except (LookupError, UnicodeDecodeError) as error:
                    raise WebRequestError(
                        HTTPStatus.BAD_REQUEST, "invalid_upload", "Invalid source name."
                    ) from error
            else:
                self._raise(HTTPStatus.BAD_REQUEST, "invalid_upload", "Unknown upload field.")
        if filename is None or content is None:
            self._raise(HTTPStatus.BAD_REQUEST, "invalid_upload", "A file is required.")
        return filename, content, source_name

    def _parse_git_request(self, body: bytes) -> GitIngestRequest:
        if self.headers.get_content_type() != "application/json":
            self._raise(
                HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                "invalid_content_type",
                "Git ingestion requests must use application/json.",
            )
        try:
            payload = json.loads(body)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise WebRequestError(
                HTTPStatus.BAD_REQUEST, "invalid_json", "Request body is not valid JSON."
            ) from error
        if not isinstance(payload, dict) or set(payload) - {"url", "destination", "ref", "name"}:
            self._raise(
                HTTPStatus.BAD_REQUEST, "invalid_git_request", "Invalid Git request fields."
            )

        def required_string(name: str, maximum: int) -> str:
            value = payload.get(name)
            if not isinstance(value, str) or not value or len(value) > maximum:
                self._raise(
                    HTTPStatus.BAD_REQUEST,
                    "invalid_git_request",
                    f"Field {name} is required and invalid.",
                )
            return value

        url = required_string("url", 2048)
        destination = required_string("destination", 80)
        ref = payload.get("ref", "main")
        name = payload.get("name")
        if not isinstance(ref, str) or not ref or len(ref) > 200:
            self._raise(HTTPStatus.BAD_REQUEST, "invalid_git_request", "Field ref is invalid.")
        if name is not None and (not isinstance(name, str) or not name or len(name) > 200):
            self._raise(HTTPStatus.BAD_REQUEST, "invalid_git_request", "Field name is invalid.")
        return GitIngestRequest(url=url, destination=destination, ref=ref, name=name)

    def _read_body(self, limit: int) -> bytes:
        if self.headers.get("Transfer-Encoding") is not None:
            self._raise(
                HTTPStatus.BAD_REQUEST,
                "unsupported_transfer_encoding",
                "Transfer-Encoding is not supported.",
            )
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            self._raise(
                HTTPStatus.LENGTH_REQUIRED, "length_required", "Content-Length is required."
            )
        try:
            length = int(raw_length)
        except ValueError as error:
            raise WebRequestError(
                HTTPStatus.BAD_REQUEST, "invalid_length", "Invalid Content-Length."
            ) from error
        if length < 0:
            self._raise(HTTPStatus.BAD_REQUEST, "invalid_length", "Invalid Content-Length.")
        if length > limit:
            self.close_connection = True
            self._raise(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                "request_too_large",
                "Request body exceeds the configured limit.",
            )
        body = self.rfile.read(length)
        if len(body) != length:
            self._raise(HTTPStatus.BAD_REQUEST, "incomplete_body", "Incomplete request body.")
        return body

    def _require_mutation_authority(self) -> None:
        supplied = self.headers.get("X-Code-Brain-CSRF", "")
        if not supplied or not hmac.compare_digest(supplied, self.application.csrf_token):
            self._raise(
                HTTPStatus.FORBIDDEN, "csrf_failed", "Mutation token is missing or invalid."
            )
        origin = self.headers.get("Origin")
        if origin is not None and not self._valid_origin(origin):
            self._raise(HTTPStatus.FORBIDDEN, "origin_failed", "Mutation origin is not allowed.")

    def _valid_host_header(self) -> bool:
        value = self.headers.get("Host")
        if value is None or any(character.isspace() for character in value):
            return False
        host = value
        port: int | None = None
        if value.startswith("["):
            closing = value.find("]")
            if closing < 0:
                return False
            host = value[1:closing]
            remainder = value[closing + 1 :]
            if remainder:
                if not remainder.startswith(":"):
                    return False
                try:
                    port = int(remainder[1:])
                except ValueError:
                    return False
        elif value.count(":") == 1:
            host, raw_port = value.rsplit(":", maxsplit=1)
            try:
                port = int(raw_port)
            except ValueError:
                return False
        elif ":" in value:
            return False
        server_port = int(self.server.server_address[1])
        return _is_loopback_host(host) and (port is None or port == server_port)

    def _valid_origin(self, origin: str) -> bool:
        try:
            parsed = urlsplit(origin)
            port = parsed.port or 80
        except ValueError:
            return False
        return (
            parsed.scheme == "http"
            and parsed.username is None
            and parsed.password is None
            and _is_loopback_host(parsed.hostname or "")
            and port == int(self.server.server_address[1])
            and parsed.path in {"", "/"}
            and not parsed.query
            and not parsed.fragment
        )

    @staticmethod
    def _optional_parameter(parameters: dict[str, list[str]], name: str) -> str | None:
        value = parameters.get(name, [""])[0].strip()
        return value or None

    def _bounded_integer(self, raw: str, *, minimum: int, maximum: int) -> int:
        try:
            value = int(raw)
        except ValueError as error:
            raise WebRequestError(
                HTTPStatus.BAD_REQUEST, "invalid_integer", "Invalid numeric parameter."
            ) from error
        if not minimum <= value <= maximum:
            self._raise(
                HTTPStatus.BAD_REQUEST,
                "invalid_integer",
                f"Numeric parameter must be between {minimum} and {maximum}.",
            )
        return value

    def _send_json(self, status: HTTPStatus, data: object) -> None:
        body = json.dumps(
            {"ok": True, "data": data},
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8", cache_control="no-store")

    def _send_error(self, status: HTTPStatus, code: str, message: str) -> None:
        body = json.dumps(
            {"ok": False, "error": {"code": code, "message": message}},
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8", cache_control="no-store")

    def _send_bytes(
        self,
        status: HTTPStatus,
        body: bytes,
        content_type: str,
        *,
        cache_control: str,
    ) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache_control)
            self.send_header("Content-Security-Policy", self._content_security_policy())
            self.send_header("Cross-Origin-Opener-Policy", "same-origin")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.end_headers()
            self.wfile.write(body)
        except (ConnectionError, TimeoutError):
            # Browsers may abandon speculative or automatic requests before a
            # small error response is written. That is a normal disconnect,
            # not an application failure worth a server traceback.
            self.close_connection = True

    @staticmethod
    def _content_security_policy() -> str:
        return (
            "default-src 'self'; base-uri 'none'; connect-src 'self'; "
            "font-src 'self'; form-action 'self'; frame-ancestors 'none'; "
            "img-src 'self' data:; object-src 'none'; script-src 'self'; style-src 'self'"
        )

    @staticmethod
    def _raise(status: HTTPStatus, code: str, message: str) -> None:
        raise WebRequestError(status, code, message)


def create_server(
    brain: Brain | str | Path,
    *,
    config: WebConfig | None = None,
    csrf_token: str | None = None,
    git_ingestor: GitIngestor | None = None,
) -> CodeBrainHTTPServer:
    selected = config or WebConfig()
    if not _is_loopback_host(selected.host):
        raise ValueError("the local web UI may only bind to a loopback address")
    application = CodeBrainWebApplication(
        brain if isinstance(brain, Brain) else Brain(brain),
        config=selected,
        csrf_token=csrf_token,
        git_ingestor=git_ingestor,
    )
    server_class = CodeBrainIPv6HTTPServer if ":" in selected.host else CodeBrainHTTPServer
    return server_class((selected.host, selected.port), application, CodeBrainRequestHandler)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Serve the loopback-only Code-Brain web UI.")
    parser.add_argument("--brain", default=os.environ.get("CODE_BRAIN_HOME", ".code-brain"))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    return parser


def main(argv: list[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)
    server = create_server(
        arguments.brain,
        config=WebConfig(host=arguments.host, port=arguments.port),
    )
    host, port = server.server_address[:2]
    print(f"Code-Brain UI listening on http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
