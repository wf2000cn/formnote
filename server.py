#!/usr/bin/env python3
"""Pure standard-library static preview & local single-instance session gateway for FormNote.

Compatible with ``python3 -I`` (isolated mode) and zero external dependencies.
Serves static assets from the repository root with ``Cache-Control: no-store``
and exposes loopback-only session APIs (``/api/health``, ``/api/sessions``)
backed by a bounded in-memory whitelist registry.
"""

from __future__ import annotations

import argparse
import functools
import ipaddress
import json
import os
import re
import secrets
import stat
import sys
import threading
import time
import urllib.parse
from collections import OrderedDict
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

ROOT_DIR = Path(__file__).resolve().parent
VERSION_FILE = ROOT_DIR / "VERSION"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 18765

SERVICE_NAME = "formnote"
CONTROL_HEADER_NAME = "X-FormNote-Control"
CONTROL_SHUTDOWN_VALUE = "shutdown"
MAX_SESSIONS = 64
MAX_SESSION_FILES = 64
MAX_REQUEST_BODY_BYTES = 1 * 1024 * 1024  # 1 MiB
MAX_SESSION_REQUEST_BYTES = MAX_REQUEST_BODY_BYTES
MAX_STL_BYTES = 128 * 1024 * 1024  # 128 MiB (aligned with Seam 5)
MAX_JSON_BYTES = 8 * 1024 * 1024  # 8 MiB (aligned with Seam 4)
STREAM_CHUNK_BYTES = 64 * 1024

SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
SID_RE = SESSION_ID_RE
ALLOWED_FILE_TYPES: Mapping[str, Tuple[str, int, str]] = {
    ".stl": ("stl", MAX_STL_BYTES, "model/stl"),
    ".json": ("json", MAX_JSON_BYTES, "application/json; charset=utf-8"),
}
ALLOWED_EXTENSIONS = ALLOWED_FILE_TYPES


def read_version(root: Path = ROOT_DIR) -> str:
    """Read FormNote version string from the repository VERSION file."""
    version_path = Path(root) / "VERSION"
    try:
        text = version_path.read_text(encoding="utf-8").strip()
        return text if text else "v0.0.0"
    except OSError:
        return "v0.0.0"


def is_loopback_address(addr: Optional[str]) -> bool:
    """Return True iff *addr* is a loopback IP (127.0.0.0/8, ::1, or ::ffff:127.x)."""
    if not addr or not isinstance(addr, str):
        return False
    host = addr.strip()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    host = host.split("%", 1)[0].strip()
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if ip.is_loopback:
        return True
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped.is_loopback
    return False


class SessionError(Exception):
    """Structured API error raised by the session registry or HTTP parser."""

    def __init__(self, status: int, error: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.error = error
        self.code = error
        self.message = message


class SessionFile:
    """Whitelisted local file entry bound to an active session."""

    __slots__ = ("index", "real_path", "name", "kind", "size", "content_type", "max_bytes")

    def __init__(
        self,
        *,
        index: int,
        real_path: str,
        name: str,
        kind: str,
        size: int,
        content_type: str,
        max_bytes: int,
    ) -> None:
        self.index = index
        self.real_path = real_path
        self.name = name
        self.kind = kind
        self.size = size
        self.content_type = content_type
        self.max_bytes = max_bytes

    def to_public_dict(self, sid: str) -> Dict[str, object]:
        return {
            "index": self.index,
            "name": self.name,
            "kind": self.kind,
            "size": self.size,
            "url": f"/api/sessions/{sid}/files/{self.index}",
        }


class SessionRecord:
    """Immutable metadata for a registered viewer session."""

    __slots__ = ("sid", "created_at", "title", "files")

    def __init__(
        self,
        *,
        sid: str,
        created_at: float,
        title: str,
        files: Tuple[SessionFile, ...],
    ) -> None:
        self.sid = sid
        self.created_at = created_at
        self.title = title
        self.files = files

    def to_public_dict(self) -> Dict[str, object]:
        return {
            "sid": self.sid,
            "createdAt": self.created_at,
            "title": self.title,
            "urlPath": f"/?session={self.sid}",
            "files": [f.to_public_dict(self.sid) for f in self.files],
        }


def validate_whitelist_file(
    raw_path: object,
    *,
    index: int,
    max_stl_bytes: int = MAX_STL_BYTES,
    max_json_bytes: int = MAX_JSON_BYTES,
) -> SessionFile:
    """Validate and resolve a single local file path against the whitelist."""
    if not isinstance(raw_path, str) or not raw_path.strip() or "\x00" in raw_path:
        raise SessionError(400, "invalid_path", "File path must be a non-empty string.")

    real_path = os.path.realpath(raw_path)
    name = os.path.basename(real_path) or "file"

    try:
        st = os.stat(real_path)
    except FileNotFoundError as exc:
        raise SessionError(404, "file_not_found", f"File not found: {name}") from exc
    except PermissionError as exc:
        raise SessionError(403, "file_unreadable", f"File is not readable: {name}") from exc
    except OSError as exc:
        raise SessionError(400, "invalid_path", f"Cannot access file: {name}") from exc

    if not stat.S_ISREG(st.st_mode):
        raise SessionError(400, "not_regular_file", f"Path is not a regular file: {name}")

    if not os.access(real_path, os.R_OK):
        raise SessionError(403, "file_unreadable", f"File is not readable: {name}")

    suffix = Path(real_path).suffix.lower()
    if suffix not in ALLOWED_FILE_TYPES:
        raise SessionError(
            400,
            "unsupported_file_type",
            f"Unsupported file extension for {name}; only .stl and .json are allowed.",
        )

    kind, _, content_type = ALLOWED_FILE_TYPES[suffix]
    max_bytes = max_stl_bytes if kind == "stl" else max_json_bytes
    if st.st_size > max_bytes:
        limit_mib = max_bytes / (1024 * 1024)
        raise SessionError(
            413,
            "file_too_large",
            f"File {name} exceeds size limit ({limit_mib:.0f} MiB).",
        )

    try:
        with open(real_path, "rb"):
            pass
    except FileNotFoundError as exc:
        raise SessionError(404, "file_not_found", f"File not found: {name}") from exc
    except PermissionError as exc:
        raise SessionError(403, "file_unreadable", f"File is not readable: {name}") from exc
    except OSError as exc:
        raise SessionError(400, "file_unreadable", f"Unable to open file: {name}") from exc

    return SessionFile(
        index=index,
        real_path=real_path,
        name=name,
        kind=kind,
        size=st.st_size,
        content_type=content_type,
        max_bytes=max_bytes,
    )


class SessionRegistry:
    """Thread-safe, memory-bounded in-memory session whitelist registry."""

    def __init__(
        self,
        *,
        max_sessions: int = MAX_SESSIONS,
        max_session_files: int = MAX_SESSION_FILES,
        max_files: Optional[int] = None,
        max_stl_bytes: int = MAX_STL_BYTES,
        max_json_bytes: int = MAX_JSON_BYTES,
    ) -> None:
        effective_max_files = max_session_files if max_files is None else max_files
        if max_sessions < 1:
            raise ValueError("max_sessions must be >= 1")
        if effective_max_files < 1:
            raise ValueError("max_session_files must be >= 1")
        self.max_sessions = max_sessions
        self.max_session_files = effective_max_files
        self.max_stl_bytes = max_stl_bytes
        self.max_json_bytes = max_json_bytes
        self._lock = threading.Lock()
        self._sessions: "OrderedDict[str, SessionRecord]" = OrderedDict()

    def count(self) -> int:
        with self._lock:
            return len(self._sessions)

    def create_session(
        self,
        files: object,
        title: object = "",
    ) -> Dict[str, object]:
        """Atomically validate all files and register a new session."""
        if not isinstance(files, list) or len(files) == 0:
            raise SessionError(
                400,
                "invalid_files",
                "Field 'files' must be a non-empty array of file paths.",
            )
        if len(files) > self.max_session_files:
            raise SessionError(
                400,
                "too_many_files",
                f"Session cannot exceed {self.max_session_files} files.",
            )
        if title is None:
            clean_title = ""
        elif isinstance(title, str):
            clean_title = title.replace("\x00", "")[:512]
        else:
            raise SessionError(400, "invalid_title", "Field 'title' must be a string.")

        validated: List[SessionFile] = []
        for idx, raw_path in enumerate(files):
            validated.append(
                validate_whitelist_file(
                    raw_path,
                    index=idx,
                    max_stl_bytes=self.max_stl_bytes,
                    max_json_bytes=self.max_json_bytes,
                )
            )

        with self._lock:
            sid = secrets.token_urlsafe(18)
            while sid in self._sessions:
                sid = secrets.token_urlsafe(18)

            while len(self._sessions) >= self.max_sessions:
                self._sessions.popitem(last=False)

            record = SessionRecord(
                sid=sid,
                created_at=round(time.time(), 3),
                title=clean_title,
                files=tuple(validated),
            )
            self._sessions[sid] = record
            return record.to_public_dict()

    register = create_session

    def get_session(self, sid: str) -> Optional[Dict[str, object]]:
        if not SESSION_ID_RE.match(sid):
            raise SessionError(400, "invalid_session_id", "Malformed session identifier.")
        with self._lock:
            record = self._sessions.get(sid)
            if record is None:
                return None
            self._sessions.move_to_end(sid)
            return record.to_public_dict()

    def get_session_file(self, sid: str, index: int) -> Optional[SessionFile]:
        if not SESSION_ID_RE.match(sid):
            raise SessionError(400, "invalid_session_id", "Malformed session identifier.")
        with self._lock:
            record = self._sessions.get(sid)
            if record is None or index < 0 or index >= len(record.files):
                return None
            self._sessions.move_to_end(sid)
            return record.files[index]


SessionStore = SessionRegistry


def _strict_json_object_pairs_hook(pairs: List[Tuple[str, object]]) -> Dict[str, object]:
    obj: Dict[str, object] = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"Duplicate JSON key: {key!r}")
        obj[key] = value
    return obj


def _reject_non_finite_constant(token: str) -> None:
    raise ValueError(f"Non-finite JSON constant not allowed: {token!r}")


def _parse_json_body(raw: bytes) -> Dict[str, object]:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SessionError(400, "invalid_encoding", "Request body must be valid UTF-8.") from exc
    try:
        payload = json.loads(
            text,
            object_pairs_hook=_strict_json_object_pairs_hook,
            parse_constant=_reject_non_finite_constant,
        )
    except ValueError as exc:
        raise SessionError(400, "invalid_json", f"Invalid JSON body: {exc}") from exc
    if not isinstance(payload, dict):
        raise SessionError(400, "invalid_json", "Request body must be a JSON object.")
    return payload


def _has_suspicious_traversal(raw_path: str) -> bool:
    lowered = raw_path.lower()
    if "\\" in lowered or "%5c" in lowered or "%2e" in lowered or "%2f" in lowered or "\x00" in raw_path:
        return True
    segments = raw_path.split("/")
    return any(seg in (".", "..") for seg in segments if seg)


class NoCacheStaticRequestHandler(SimpleHTTPRequestHandler):
    """Static file handler with no-store caching and loopback-only session APIs."""

    def __init__(
        self,
        *args,
        directory: Optional[str] = None,
        quiet: bool = False,
        registry: Optional[SessionRegistry] = None,
        version: Optional[str] = None,
        **kwargs,
    ) -> None:
        self._quiet = quiet
        self._registry = registry
        self._version = version or read_version()
        super().__init__(*args, directory=directory or str(ROOT_DIR), **kwargs)

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        if not self._quiet:
            super().log_message(format, *args)

    def _get_registry(self) -> SessionRegistry:
        if self._registry is not None:
            return self._registry
        server_registry = getattr(self.server, "session_registry", None)
        if server_registry is None:
            server_registry = SessionRegistry()
            self.server.session_registry = server_registry  # type: ignore[attr-defined]
            self.server.session_store = server_registry  # type: ignore[attr-defined]
        return server_registry

    def _send_json(self, status: int, payload: Mapping[str, object], *, head_only: bool = False) -> None:
        body = json.dumps(payload, ensure_ascii=True, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def _send_api_error(self, status: int, error: str, message: str, *, head_only: bool = False) -> None:
        self._send_json(status, {"error": error, "message": message}, head_only=head_only)

    def _is_api_path(self) -> Tuple[bool, str]:
        parsed = urllib.parse.urlsplit(self.path)
        raw_path = parsed.path
        return (raw_path == "/api" or raw_path.startswith("/api/")), raw_path

    def _require_loopback(self, *, head_only: bool = False) -> bool:
        peer_ip = self.client_address[0] if self.client_address else ""
        if not is_loopback_address(peer_ip):
            self._send_api_error(
                403,
                "loopback_only",
                "FormNote session API is restricted to loopback clients.",
                head_only=head_only,
            )
            return False
        return True

    def _check_static_bounds(self) -> bool:
        raw_path = urllib.parse.urlsplit(self.path).path
        if _has_suspicious_traversal(raw_path):
            self.send_error(403, "Forbidden path")
            return False
        translated = self.translate_path(self.path)
        root_real = os.path.realpath(self.directory)
        target_real = os.path.realpath(translated)
        try:
            common = os.path.commonpath([root_real, target_real])
        except ValueError:
            self.send_error(403, "Forbidden path")
            return False
        if common != root_real:
            self.send_error(403, "Forbidden path")
            return False
        return True

    def _handle_api_get(self, raw_path: str, *, head_only: bool = False) -> None:
        if not self._require_loopback(head_only=head_only):
            return
        if _has_suspicious_traversal(raw_path):
            self._send_api_error(400, "invalid_path", "Path traversal is not allowed.", head_only=head_only)
            return

        segments = [seg for seg in raw_path.split("/") if seg]
        registry = self._get_registry()

        if segments == ["api", "health"]:
            bound_host, bound_port = self.server.server_address[:2]
            self._send_json(
                200,
                {
                    "status": "ok",
                    "service": SERVICE_NAME,
                    "version": self._version,
                    "pid": os.getpid(),
                    "host": str(bound_host),
                    "port": int(bound_port),
                    "sessions": registry.count(),
                },
                head_only=head_only,
            )
            return

        if segments == ["api", "sessions"]:
            self._send_api_error(405, "method_not_allowed", "Use POST /api/sessions.", head_only=head_only)
            return

        if segments == ["api", "shutdown"]:
            self._send_api_error(405, "method_not_allowed", "Use POST /api/shutdown.", head_only=head_only)
            return

        if len(segments) == 3 and segments[0] == "api" and segments[1] == "sessions":
            sid = segments[2]
            try:
                session = registry.get_session(sid)
            except SessionError as exc:
                self._send_api_error(exc.status, exc.error, exc.message, head_only=head_only)
                return
            if session is None:
                self._send_api_error(404, "session_not_found", "Session not found.", head_only=head_only)
                return
            self._send_json(200, session, head_only=head_only)
            return

        if (
            len(segments) == 5
            and segments[0] == "api"
            and segments[1] == "sessions"
            and segments[3] == "files"
        ):
            sid = segments[2]
            idx_str = segments[4]
            if not idx_str.isdigit():
                self._send_api_error(
                    400,
                    "invalid_file_index",
                    "File index must be a non-negative integer.",
                    head_only=head_only,
                )
                return
            idx = int(idx_str)
            try:
                entry = registry.get_session_file(sid, idx)
            except SessionError as exc:
                self._send_api_error(exc.status, exc.error, exc.message, head_only=head_only)
                return
            if entry is None:
                self._send_api_error(
                    404,
                    "session_file_not_found",
                    "Session or file index not found.",
                    head_only=head_only,
                )
                return
            self._stream_session_file(entry, head_only=head_only)
            return

        self._send_api_error(404, "not_found", "Unknown API endpoint.", head_only=head_only)

    def _stream_session_file(self, entry: SessionFile, *, head_only: bool = False) -> None:
        try:
            fh = open(entry.real_path, "rb")
        except OSError:
            self._send_api_error(
                410,
                "file_gone",
                f"Registered file is no longer available: {entry.name}",
                head_only=head_only,
            )
            return

        with fh:
            try:
                st = os.fstat(fh.fileno())
            except OSError:
                self._send_api_error(
                    410,
                    "file_gone",
                    f"Registered file is no longer available: {entry.name}",
                    head_only=head_only,
                )
                return

            if not stat.S_ISREG(st.st_mode):
                self._send_api_error(
                    410,
                    "file_gone",
                    f"Registered file is no longer a regular file: {entry.name}",
                    head_only=head_only,
                )
                return

            if st.st_size > entry.max_bytes:
                self._send_api_error(
                    413,
                    "file_too_large",
                    f"Registered file exceeds size limit: {entry.name}",
                    head_only=head_only,
                )
                return

            self.send_response(200)
            self.send_header("Content-Type", entry.content_type)
            self.send_header("Content-Length", str(st.st_size))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if head_only:
                return
            remaining = st.st_size
            while remaining > 0:
                chunk = fh.read(min(STREAM_CHUNK_BYTES, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def do_GET(self) -> None:  # noqa: N802
        is_api, raw_path = self._is_api_path()
        if is_api:
            self._handle_api_get(raw_path, head_only=False)
            return
        if not self._check_static_bounds():
            return
        super().do_GET()

    def do_HEAD(self) -> None:  # noqa: N802
        is_api, raw_path = self._is_api_path()
        if is_api:
            self._handle_api_get(raw_path, head_only=True)
            return
        if not self._check_static_bounds():
            return
        super().do_HEAD()

    def do_POST(self) -> None:  # noqa: N802
        is_api, raw_path = self._is_api_path()
        if not is_api:
            self.send_error(405, "Method Not Allowed")
            return
        if not self._require_loopback():
            return
        if _has_suspicious_traversal(raw_path):
            self._send_api_error(400, "invalid_path", "Path traversal is not allowed.")
            return

        segments = [seg for seg in raw_path.split("/") if seg]
        if segments == ["api", "shutdown"]:
            if self.headers.get("Origin") is not None:
                self._send_api_error(
                    403,
                    "forbidden_origin",
                    "Browser cross-origin shutdown requests are not allowed.",
                )
                return
            if (self.headers.get(CONTROL_HEADER_NAME) or "").strip() != CONTROL_SHUTDOWN_VALUE:
                self._send_api_error(
                    403,
                    "forbidden_control",
                    f"Missing or invalid {CONTROL_HEADER_NAME} header.",
                )
                return
            self._send_json(
                200,
                {
                    "status": "stopping",
                    "service": SERVICE_NAME,
                    "version": self._version,
                    "pid": os.getpid(),
                },
            )
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return

        if segments != ["api", "sessions"]:
            if segments == ["api", "health"]:
                self._send_api_error(405, "method_not_allowed", "Use GET /api/health.")
            else:
                self._send_api_error(404, "not_found", "Unknown API endpoint.")
            return

        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            self._send_api_error(411, "length_required", "Content-Length header is required.")
            return
        try:
            content_length = int(raw_len.strip())
        except ValueError:
            self._send_api_error(400, "invalid_content_length", "Invalid Content-Length header.")
            return
        if content_length < 0:
            self._send_api_error(400, "invalid_content_length", "Content-Length must be non-negative.")
            return
        if content_length > MAX_REQUEST_BODY_BYTES:
            self._send_api_error(
                413,
                "payload_too_large",
                "Request body exceeds 1 MiB limit.",
            )
            return

        raw_body = self.rfile.read(content_length)
        try:
            payload = _parse_json_body(raw_body)
            session = self._get_registry().create_session(
                files=payload.get("files"),
                title=payload.get("title", ""),
            )
        except SessionError as exc:
            self._send_api_error(exc.status, exc.error, exc.message)
            return

        self._send_json(201, session)


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    """Threaded HTTP server with SO_REUSEADDR enabled for fast restarts."""

    allow_reuse_address = True
    daemon_threads = True


def _parse_port_value(raw: str, source: str) -> int:
    try:
        port = int(str(raw).strip())
    except ValueError as exc:
        raise ValueError(f"Invalid port from {source}: {raw!r}") from exc
    if not (0 <= port <= 65535):
        raise ValueError(f"Port from {source} out of range (0-65535): {port}")
    return port


def resolve_port(
    cli_port: Optional[int] = None,
    env: Optional[Mapping[str, str]] = None,
) -> int:
    """Resolve listen port with precedence: --port > PORT env > DEFAULT_PORT."""
    if cli_port is not None:
        return _parse_port_value(str(cli_port), "--port")
    env_map = os.environ if env is None else env
    env_port = env_map.get("PORT")
    if env_port is not None and env_port.strip() != "":
        return _parse_port_value(env_port, "PORT")
    return DEFAULT_PORT


def parse_args(
    argv: Optional[Sequence[str]] = None,
    env: Optional[Mapping[str, str]] = None,
) -> argparse.Namespace:
    """Parse CLI arguments and resolve effective host/port."""
    parser = argparse.ArgumentParser(
        description="Serve FormNote static assets and local session gateway (no-store)."
    )
    parser.add_argument(
        "--host",
        default=DEFAULT_HOST,
        help=f"Bind address (default: {DEFAULT_HOST})",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help=f"Listen port (overrides PORT env; default: {DEFAULT_PORT})",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress per-request access logs.",
    )
    args = parser.parse_args(argv)
    try:
        args.port = resolve_port(cli_port=args.port, env=env)
    except ValueError as exc:
        parser.error(str(exc))
    return args


def create_server(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    directory: Path = ROOT_DIR,
    quiet: bool = False,
    registry: Optional[SessionRegistry] = None,
    max_sessions: int = MAX_SESSIONS,
    max_files: int = MAX_SESSION_FILES,
) -> ReusableThreadingHTTPServer:
    """Create a configured static preview and session gateway server instance."""
    resolved_dir = str(Path(directory).resolve())
    session_registry = (
        registry
        if registry is not None
        else SessionRegistry(max_sessions=max_sessions, max_session_files=max_files)
    )
    version = read_version(Path(resolved_dir))
    handler_cls = functools.partial(
        NoCacheStaticRequestHandler,
        directory=resolved_dir,
        quiet=quiet,
        registry=session_registry,
        version=version,
    )
    server = ReusableThreadingHTTPServer((host, port), handler_cls)
    server.session_registry = session_registry  # type: ignore[attr-defined]
    server.session_store = session_registry  # type: ignore[attr-defined]
    return server


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    server = create_server(
        host=args.host,
        port=args.port,
        directory=ROOT_DIR,
        quiet=args.quiet,
    )
    bound_host, bound_port = server.server_address[:2]
    print(
        f"FormNote session gateway serving {ROOT_DIR} at http://{bound_host}:{bound_port}/",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
