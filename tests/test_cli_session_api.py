#!/usr/bin/env python3
"""Unit, integration, and acceptance tests for FormNote single-instance session gateway & global CLI.

Covers GLOSSARY.md Seam 6 (server.py session API & security boundaries) and Seam 7
(bin/formnote & scripts/formnote_cli.py subcommands, auto-start, single-instance PID reuse,
multi-STL/JSON registration, illegal path/loopback interception, and lossless plan forwarding).

Pure Python 3 standard library; compatible with ``python3 -I``.
"""

from __future__ import annotations

import functools
import importlib.util
import io
import json
import os
import re
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
SERVER_PY = ROOT / "server.py"
CLI_PY = ROOT / "scripts" / "formnote_cli.py"
BIN_FORMNOTE = ROOT / "bin" / "formnote"
PLAN_PY = ROOT / "skill" / "formnote" / "scripts" / "plan.py"
VERSION_FILE = ROOT / "VERSION"

SID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.2):
            return True
    except OSError:
        return False


def _no_proxy_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _http_request(
    url: str,
    *,
    method: str = "GET",
    body: Optional[bytes] = None,
    headers: Optional[Dict[str, str]] = None,
) -> Tuple[int, Dict[str, str], bytes]:
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    opener = _no_proxy_opener()
    try:
        with opener.open(req, timeout=5) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as exc:
        try:
            data = exc.read()
            hdrs = {k.lower(): v for k, v in exc.headers.items()}
            return exc.code, hdrs, data
        finally:
            exc.close()


def _raw_http_request(host: str, port: int, request_line: str) -> Tuple[int, bytes]:
    """Send an exact HTTP/1.1 request line over TCP without client-side path normalization."""
    raw = (
        f"{request_line}\r\n"
        f"Host: {host}:{port}\r\n"
        f"Connection: close\r\n"
        f"\r\n"
    ).encode("ascii")
    with socket.create_connection((host, port), timeout=5) as sock:
        sock.sendall(raw)
        chunks = []
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            chunks.append(chunk)
    resp = b"".join(chunks)
    header_part, _, body = resp.partition(b"\r\n\r\n")
    status_line = header_part.split(b"\r\n", 1)[0].decode("ascii", errors="replace")
    status_code = int(status_line.split()[1])
    return status_code, body


def _make_minimal_stl_bytes(label: bytes = b"FormNote test STL") -> bytes:
    """Create a valid 1-triangle binary STL payload (80 + 4 + 50 = 134 bytes)."""
    header = label[:80].ljust(80, b"\x00")
    count = struct.pack("<I", 1)
    tri = struct.pack(
        "<12fH",
        0.0, 0.0, 1.0,  # normal
        0.0, 0.0, 0.0,  # v1
        10.0, 0.0, 0.0,  # v2
        0.0, 10.0, 0.0,  # v3
        0,  # attr
    )
    return header + count + tri


def _make_valid_review_json(filename: str = "assembly.stl") -> bytes:
    payload = {
        "schema": "cad-review/2",
        "filename": filename,
        "modelKey": "deadbeef",
        "units": "mm",
        "space": "assembled-before-review-translation",
        "parts": [
            {"partId": "Jade", "translation": [0, 0, 0], "visible": True},
            {"partId": "Amber", "translation": [0, 0, 0], "visible": True},
        ],
        "annotations": [],
        "boxes": [],
        "measurements": [],
    }
    return json.dumps(payload, ensure_ascii=True).encode("utf-8")


def _terminate_pid(pid: int) -> None:
    if pid <= 0 or pid == os.getpid():
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.05)
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


class TestLoopbackAndSecurityUnits(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server_mod = _load_module("formnote_server_unit", SERVER_PY)
        cls.cli_mod = _load_module("formnote_cli_unit", CLI_PY)

    def test_is_loopback_address_strict(self) -> None:
        for ip in ("127.0.0.1", "127.0.1.1", "::1", "[::1]", "::ffff:127.0.0.1"):
            self.assertTrue(self.server_mod.is_loopback_address(ip), f"expected loopback: {ip}")
        for ip in ("0.0.0.0", "192.168.1.25", "10.0.0.1", "8.8.8.8", "2001:db8::1", "::ffff:192.168.1.25", "not-an-ip", "", None):
            self.assertFalse(self.server_mod.is_loopback_address(ip), f"expected non-loopback: {ip}")

    def test_non_loopback_client_rejected_with_403_unit(self) -> None:
        """Simulate a remote LAN client hitting /api/* even if server bound to 0.0.0.0."""
        server = self.server_mod.create_server(host="127.0.0.1", port=0, quiet=True)
        try:
            def _invoke(method: str, path: str, body: bytes = b"") -> Tuple[int, Dict[str, Any]]:
                raw_req = (
                    f"{method} {path} HTTP/1.1\r\n"
                    f"Host: 127.0.0.1\r\n"
                    f"Content-Length: {len(body)}\r\n"
                    f"\r\n"
                ).encode("ascii") + body

                class _FakeSocket:
                    def __init__(self, data: bytes) -> None:
                        self._in = io.BytesIO(data)
                        self._out = io.BytesIO()

                    def makefile(self, mode: str, *args, **kwargs):
                        return self._in if "r" in mode else self._out

                    def sendall(self, data: bytes) -> None:
                        self._out.write(data)

                    def close(self) -> None:
                        pass

                sock = _FakeSocket(raw_req)
                server.RequestHandlerClass(sock, ("192.168.1.88", 54321), server)
                raw_resp = sock._out.getvalue()
                head, _, resp_body = raw_resp.partition(b"\r\n\r\n")
                status_line = head.split(b"\r\n", 1)[0].decode("ascii")
                status_code = int(status_line.split(" ", 2)[1])
                return status_code, json.loads(resp_body.decode("utf-8"))

            for method, path in (
                ("GET", "/api/health"),
                ("POST", "/api/sessions"),
                ("GET", "/api/sessions/abc123"),
                ("GET", "/api/sessions/abc123/files/0"),
            ):
                status, payload = _invoke(method, path, b"{}" if method == "POST" else b"")
                self.assertEqual(status, 403, f"expected 403 for {method} {path}")
                self.assertEqual(payload.get("error"), "loopback_only")
        finally:
            server.server_close()

    def test_non_loopback_peer_rejected_with_403_over_http(self) -> None:
        class SpoofedRemoteHandler(self.server_mod.NoCacheStaticRequestHandler):
            def setup(self) -> None:
                super().setup()
                self.client_address = ("192.168.1.99", 54321)

        with tempfile.TemporaryDirectory() as tmpdir:
            sample = Path(tmpdir) / "part.stl"
            sample.write_bytes(_make_minimal_stl_bytes())
            registry = self.server_mod.SessionRegistry()
            pre_session = registry.create_session([str(sample)], title="pre")
            sid = pre_session["sid"]

            handler_cls = functools.partial(
                SpoofedRemoteHandler,
                directory=str(ROOT),
                quiet=True,
                registry=registry,
            )
            srv = self.server_mod.ReusableThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
            srv.session_registry = registry
            srv.session_store = registry
            port = srv.server_address[1]
            base = f"http://127.0.0.1:{port}"
            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            try:
                checks = [
                    ("GET", f"{base}/api/health", None),
                    ("POST", f"{base}/api/sessions", json.dumps({"files": [str(sample)]}).encode("utf-8")),
                    ("GET", f"{base}/api/sessions/{sid}", None),
                    ("GET", f"{base}/api/sessions/{sid}/files/0", None),
                ]
                for method, url, body in checks:
                    st, hdrs, raw = _http_request(url, method=method, body=body)
                    self.assertEqual(st, 403, f"Expected 403 for {method} {url}, got {st}")
                    self.assertEqual(hdrs.get("cache-control"), "no-store")
                    self.assertEqual(json.loads(raw.decode("utf-8"))["error"], "loopback_only")
            finally:
                srv.shutdown()
                srv.server_close()
                thread.join(timeout=3)

    def test_headless_detection(self) -> None:
        if sys.platform.startswith("linux"):
            self.assertFalse(self.cli_mod.has_graphical_environment({"DISPLAY": "", "WAYLAND_DISPLAY": ""}))
            self.assertTrue(self.cli_mod.has_graphical_environment({"DISPLAY": ":0"}))
            self.assertTrue(self.cli_mod.has_graphical_environment({"WAYLAND_DISPLAY": "wayland-0"}))


class TestSessionGatewayHTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server_mod = _load_module("formnote_server_http", SERVER_PY)
        cls.server = cls.server_mod.create_server(
            host="127.0.0.1",
            port=0,
            quiet=True,
            max_sessions=3,
            max_files=4,
        )
        cls.port = cls.server.server_address[1]
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=3)

    def test_health_endpoint_contract(self) -> None:
        status, hdrs, raw = _http_request(f"{self.base}/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(hdrs.get("cache-control"), "no-store")
        self.assertEqual(hdrs.get("content-type"), "application/json; charset=utf-8")
        data = json.loads(raw.decode("utf-8"))
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["service"], "formnote")
        self.assertEqual(data["version"], VERSION_FILE.read_text(encoding="utf-8").strip())
        self.assertEqual(data["pid"], os.getpid())
        self.assertEqual(data["host"], "127.0.0.1")
        self.assertEqual(data["port"], self.port)
        self.assertIsInstance(data["sessions"], int)

    def test_register_fetch_and_stream_multi_stl_and_json(self) -> None:
        with tempfile.TemporaryDirectory(prefix="fn_secret_dir_") as tmpdir:
            tmp = Path(tmpdir)
            stl_bytes_a = _make_minimal_stl_bytes(b"HousingBase")
            stl_bytes_b = _make_minimal_stl_bytes(b"CoverUpper")
            json_bytes = _make_valid_review_json("housing_base.stl")
            stl_a = tmp / "housing_base.stl"
            stl_b = tmp / "COVER_UPPER.STL"  # uppercase extension must be accepted
            rev_json = tmp / "review.JSON"
            stl_a.write_bytes(stl_bytes_a)
            stl_b.write_bytes(stl_bytes_b)
            rev_json.write_bytes(json_bytes)

            req_body = json.dumps(
                {"files": [str(stl_a), str(stl_b), str(rev_json)], "title": "Inspect Bracket"}
            ).encode("utf-8")
            status, hdrs, raw = _http_request(
                f"{self.base}/api/sessions",
                method="POST",
                body=req_body,
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(status, 201)
            self.assertEqual(hdrs.get("cache-control"), "no-store")
            self.assertEqual(hdrs.get("content-type"), "application/json; charset=utf-8")
            # Host absolute path must never be leaked to frontend
            raw_text = raw.decode("utf-8")
            self.assertNotIn(tmpdir, raw_text)
            self.assertNotIn("fn_secret_dir_", raw_text)

            manifest = json.loads(raw_text)
            sid = manifest["sid"]
            self.assertRegex(sid, SID_RE)
            self.assertEqual(manifest["title"], "Inspect Bracket")
            self.assertEqual(manifest["urlPath"], f"/?session={sid}")
            self.assertEqual(len(manifest["files"]), 3)

            expected = [
                ("housing_base.stl", "stl", stl_bytes_a, "model/stl"),
                ("COVER_UPPER.STL", "stl", stl_bytes_b, "model/stl"),
                ("review.JSON", "json", json_bytes, "application/json; charset=utf-8"),
            ]
            for idx, (name, kind, expected_bytes, expected_ct) in enumerate(expected):
                meta = manifest["files"][idx]
                self.assertEqual(meta["index"], idx)
                self.assertEqual(meta["name"], name)
                self.assertEqual(meta["kind"], kind)
                self.assertEqual(meta["size"], len(expected_bytes))
                self.assertEqual(meta["url"], f"/api/sessions/{sid}/files/{idx}")

                f_status, f_hdrs, f_raw = _http_request(f"{self.base}{meta['url']}")
                self.assertEqual(f_status, 200)
                self.assertEqual(f_hdrs.get("cache-control"), "no-store")
                self.assertEqual(f_hdrs.get("x-content-type-options"), "nosniff")
                self.assertEqual(f_hdrs.get("content-type"), expected_ct)
                self.assertEqual(f_raw, expected_bytes)

            # GET /api/sessions/<sid>
            s_status, s_hdrs, s_raw = _http_request(f"{self.base}/api/sessions/{sid}")
            self.assertEqual(s_status, 200)
            self.assertEqual(s_hdrs.get("cache-control"), "no-store")
            self.assertNotIn(tmpdir, s_raw.decode("utf-8"))
            self.assertEqual(json.loads(s_raw.decode("utf-8")), manifest)

            # Deleted file after registration returns 410 Gone
            stl_b.unlink()
            gone_status, _, gone_raw = _http_request(f"{self.base}/api/sessions/{sid}/files/1")
            self.assertEqual(gone_status, 410)
            self.assertEqual(json.loads(gone_raw.decode("utf-8"))["error"], "file_gone")

    def test_whitelist_validation_and_limits(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            valid_stl = tmp / "ok.stl"
            valid_stl.write_bytes(_make_minimal_stl_bytes())

            # 1. Disallowed extension -> 400
            txt_file = tmp / "secret.txt"
            txt_file.write_text("nope", encoding="utf-8")
            st, _, raw = _http_request(
                f"{self.base}/api/sessions",
                method="POST",
                body=json.dumps({"files": [str(txt_file)]}).encode("utf-8"),
            )
            self.assertEqual(st, 400)
            self.assertEqual(json.loads(raw)["error"], "unsupported_file_type")

            # 2. Missing file & dangling symlink -> 404
            missing = tmp / "missing.stl"
            dangling = tmp / "dangling.stl"
            os.symlink(str(missing), str(dangling))
            for missing_path in (missing, dangling):
                st, _, raw = _http_request(
                    f"{self.base}/api/sessions",
                    method="POST",
                    body=json.dumps({"files": [str(missing_path)]}).encode("utf-8"),
                )
                self.assertEqual(st, 404)
                self.assertEqual(json.loads(raw)["error"], "file_not_found")

            # 3. Directory instead of regular file -> 400
            dir_stl = tmp / "fake.stl"
            dir_stl.mkdir()
            st, _, raw = _http_request(
                f"{self.base}/api/sessions",
                method="POST",
                body=json.dumps({"files": [str(dir_stl)]}).encode("utf-8"),
            )
            self.assertEqual(st, 400)
            self.assertEqual(json.loads(raw)["error"], "not_regular_file")

            # 4. FIFO/pipe instead of regular file -> 400
            if hasattr(os, "mkfifo"):
                fifo_stl = tmp / "pipe.stl"
                os.mkfifo(fifo_stl)
                st, _, raw = _http_request(
                    f"{self.base}/api/sessions",
                    method="POST",
                    body=json.dumps({"files": [str(fifo_stl)]}).encode("utf-8"),
                )
                self.assertEqual(st, 400)
                self.assertEqual(json.loads(raw)["error"], "not_regular_file")

            # 5. Oversized JSON (> 8 MiB sparse file) -> 413
            big_json = tmp / "huge.json"
            with open(big_json, "wb") as fh:
                fh.truncate(8 * 1024 * 1024 + 1)
            st, _, raw = _http_request(
                f"{self.base}/api/sessions",
                method="POST",
                body=json.dumps({"files": [str(big_json)]}).encode("utf-8"),
            )
            self.assertEqual(st, 413)
            self.assertEqual(json.loads(raw)["error"], "file_too_large")

            # 6. Oversized STL (> 128 MiB sparse file) -> 413
            big_stl = tmp / "huge.stl"
            with open(big_stl, "wb") as fh:
                fh.truncate(128 * 1024 * 1024 + 1)
            st, _, raw = _http_request(
                f"{self.base}/api/sessions",
                method="POST",
                body=json.dumps({"files": [str(big_stl)]}).encode("utf-8"),
            )
            self.assertEqual(st, 413)
            self.assertEqual(json.loads(raw)["error"], "file_too_large")

            # 7. Oversized POST body (> 1 MiB) -> 413
            st, _, raw = _http_request(
                f"{self.base}/api/sessions",
                method="POST",
                body=b" " * (1 * 1024 * 1024 + 10),
            )
            self.assertEqual(st, 413)
            self.assertEqual(json.loads(raw)["error"], "payload_too_large")

            # 8. Non-finite JSON (NaN) -> 400
            st, _, raw = _http_request(
                f"{self.base}/api/sessions",
                method="POST",
                body=b'{"files": [], "title": NaN}',
            )
            self.assertEqual(st, 400)
            self.assertEqual(json.loads(raw)["error"], "invalid_json")

            # 9. Atomic rejection: 1 valid + 1 invalid does not register session
            before_count = self.server.session_store.count()
            st, _, _ = _http_request(
                f"{self.base}/api/sessions",
                method="POST",
                body=json.dumps({"files": [str(valid_stl), str(txt_file)]}).encode("utf-8"),
            )
            self.assertEqual(st, 400)
            self.assertEqual(self.server.session_store.count(), before_count)

            # 10. Too many files (> max_files=4) -> 400
            st, _, raw = _http_request(
                f"{self.base}/api/sessions",
                method="POST",
                body=json.dumps({"files": [str(valid_stl)] * 5}).encode("utf-8"),
            )
            self.assertEqual(st, 400)
            self.assertEqual(json.loads(raw)["error"], "too_many_files")

    def test_path_traversal_and_invalid_ids_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            valid_stl = Path(tmpdir) / "part.stl"
            valid_stl.write_bytes(_make_minimal_stl_bytes())
            st, _, raw = _http_request(
                f"{self.base}/api/sessions",
                method="POST",
                body=json.dumps({"files": [str(valid_stl)]}).encode("utf-8"),
            )
            self.assertEqual(st, 201)
            sid = json.loads(raw)["sid"]

            for bad_path in (
                "/api/sessions/..%2F..%2Fetc%2Fpasswd",
                "/api/sessions/bad.sid!",
                "/api/sessions/nonexistent_sid_123",
                "/api/sessions/nonexistent_sid_123/files/0",
                "/api/sessions/nonexistent_sid_123/files/-1",
                "/api/sessions/nonexistent_sid_123/files/../../etc/passwd",
            ):
                code, hdrs, _ = _http_request(f"{self.base}{bad_path}")
                self.assertIn(code, (400, 404), f"unexpected status {code} for {bad_path}")
                self.assertEqual(hdrs.get("cache-control"), "no-store")

            # Raw TCP requests without client-side path normalization
            raw_traversal_requests = [
                f"GET /api/sessions/{sid}/files/../../etc/passwd HTTP/1.1",
                f"GET /api/sessions/{sid}/files/%2e%2e%2fserver.py HTTP/1.1",
                f"GET /api/sessions/{sid}/files/..%5cserver.py HTTP/1.1",
                "GET /api/sessions/../health HTTP/1.1",
                "GET /api/sessions/bad$sid! HTTP/1.1",
                f"GET /api/sessions/{sid}/files/-1 HTTP/1.1",
                f"GET /api/sessions/{sid}/files/999 HTTP/1.1",
            ]
            for req_line in raw_traversal_requests:
                code, body = _raw_http_request("127.0.0.1", self.port, req_line)
                self.assertIn(code, (400, 404), f"Expected 400/404 for {req_line!r}, got {code}")
                self.assertNotIn(b"root:x:0:0", body)
                self.assertNotIn(b"ReusableThreadingHTTPServer", body)

    def test_session_capacity_eviction(self) -> None:
        """max_sessions=3 must evict the oldest session without unbounded memory growth."""
        with tempfile.TemporaryDirectory() as tmpdir:
            stl_path = Path(tmpdir) / "cube.stl"
            stl_path.write_bytes(_make_minimal_stl_bytes())

            sids = []
            for i in range(4):
                st, _, raw = _http_request(
                    f"{self.base}/api/sessions",
                    method="POST",
                    body=json.dumps({"files": [str(stl_path)], "title": f"s{i}"}).encode("utf-8"),
                )
                self.assertEqual(st, 201)
                sids.append(json.loads(raw)["sid"])

            self.assertLessEqual(self.server.session_store.count(), 3)
            # First session should have been evicted
            st0, _, _ = _http_request(f"{self.base}/api/sessions/{sids[0]}")
            self.assertEqual(st0, 404)
            # Latest session must still exist
            st3, _, _ = _http_request(f"{self.base}/api/sessions/{sids[-1]}")
            self.assertEqual(st3, 200)


class TestGlobalCLIIntegration(unittest.TestCase):
    def test_bin_formnote_executable_and_symlink_invocation(self) -> None:
        self.assertTrue(BIN_FORMNOTE.is_file(), "bin/formnote must exist")
        self.assertTrue(os.access(BIN_FORMNOTE, os.X_OK), "bin/formnote must be executable")

        with tempfile.TemporaryDirectory() as tmpdir:
            link_path = Path(tmpdir) / "formnote"
            os.symlink(BIN_FORMNOTE, link_path)

            proc = subprocess.run(
                [str(link_path), "--version"],
                cwd=tmpdir,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            self.assertEqual(proc.stdout.strip(), VERSION_FILE.read_text(encoding="utf-8").strip())

    def test_view_autostart_reuse_status_and_headless(self) -> None:
        port = _find_free_port()
        server_pid: Optional[int] = None

        with tempfile.TemporaryDirectory(prefix="fn_cli_e2e_") as tmpdir:
            tmp = Path(tmpdir)
            symlink_bin = tmp / "formnote-link"
            os.symlink(BIN_FORMNOTE, symlink_bin)

            stl_a = tmp / "alpha.stl"
            stl_b = tmp / "beta.STL"
            stl_c = tmp / "gamma.stl"
            rev_json = tmp / "review.json"
            stl_bytes = _make_minimal_stl_bytes(b"Alpha")
            rev_bytes = _make_valid_review_json("alpha.stl")
            stl_a.write_bytes(stl_bytes)
            stl_b.write_bytes(_make_minimal_stl_bytes(b"Beta"))
            stl_c.write_bytes(_make_minimal_stl_bytes(b"Gamma"))
            rev_json.write_bytes(rev_bytes)

            # 1. status before server starts -> exit 1
            st_down = subprocess.run(
                [str(symlink_bin), "status", "--port", str(port), "--json"],
                cwd=tmpdir,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(st_down.returncode, 1)
            down_obj = json.loads(st_down.stdout.strip())
            self.assertEqual(down_obj["status"], "stopped")

            try:
                # 2. formnote view with relative multi-STL + JSON paths and --no-open -> auto-starts server
                view1 = subprocess.run(
                    [
                        str(symlink_bin),
                        "view",
                        "alpha.stl",
                        "beta.STL",
                        "review.json",
                        "--port",
                        str(port),
                        "--no-open",
                        "--title",
                        "First Session",
                    ],
                    cwd=tmpdir,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(view1.returncode, 0, msg=view1.stderr)
                url1 = view1.stdout.strip()
                parsed1 = urllib.parse.urlsplit(url1)
                self.assertEqual(parsed1.scheme, "http")
                self.assertEqual(parsed1.hostname, "127.0.0.1")
                self.assertEqual(parsed1.port, port)
                sid1 = urllib.parse.parse_qs(parsed1.query).get("session", [""])[0]
                self.assertRegex(sid1, SID_RE)

                # 3. status now healthy -> exit 0, capture PID
                st_up = subprocess.run(
                    [str(symlink_bin), "status", "--port", str(port), "--json"],
                    cwd=tmpdir,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(st_up.returncode, 0, msg=st_up.stderr)
                up_obj = json.loads(st_up.stdout.strip())
                self.assertEqual(up_obj["status"], "ok")
                self.assertEqual(up_obj["port"], port)
                self.assertEqual(up_obj["sessions"], 1)
                server_pid = int(up_obj["pid"])

                # 4. Second formnote view in headless env (no DISPLAY/WAYLAND_DISPLAY, no --no-open)
                #    must reuse the same server PID and succeed without crashing
                headless_env = os.environ.copy()
                headless_env.pop("DISPLAY", None)
                headless_env.pop("WAYLAND_DISPLAY", None)
                view2 = subprocess.run(
                    [str(symlink_bin), "view", str(stl_c), "--port", str(port)],
                    cwd=tmpdir,
                    env=headless_env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(view2.returncode, 0, msg=view2.stderr)
                url2 = view2.stdout.strip()
                self.assertTrue(url2.startswith(f"http://127.0.0.1:{port}/?session="))
                sid2 = url2.split("?session=", 1)[1]
                self.assertNotEqual(sid1, sid2)

                st_up2 = subprocess.run(
                    [str(symlink_bin), "status", "--port", str(port), "--json"],
                    cwd=tmpdir,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(st_up2.returncode, 0)
                up_obj2 = json.loads(st_up2.stdout.strip())
                self.assertEqual(int(up_obj2["pid"]), server_pid, "Expected single-instance server reuse")
                self.assertEqual(up_obj2["sessions"], 2)

                # Both sessions remain readable and downloadable from the single shared instance
                s1_status, _, s1_raw = _http_request(f"http://127.0.0.1:{port}/api/sessions/{sid1}")
                self.assertEqual(s1_status, 200)
                s1_data = json.loads(s1_raw.decode("utf-8"))
                self.assertEqual([f["name"] for f in s1_data["files"]], ["alpha.stl", "beta.STL", "review.json"])
                self.assertEqual([f["kind"] for f in s1_data["files"]], ["stl", "stl", "json"])

                f_status, _, f_bytes = _http_request(
                    f"http://127.0.0.1:{port}/api/sessions/{sid1}/files/0"
                )
                self.assertEqual(f_status, 200)
                self.assertEqual(f_bytes, stl_bytes)
            finally:
                if server_pid is not None:
                    _terminate_pid(server_pid)

    def test_view_rejects_invalid_inputs_and_non_loopback_host(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            bad = tmp / "notes.txt"
            bad.write_text("hello", encoding="utf-8")
            good = tmp / "good.stl"
            good.write_bytes(_make_minimal_stl_bytes())

            p1 = subprocess.run(
                [str(BIN_FORMNOTE), "view", str(bad), "--no-open"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(p1.returncode, 0)
            self.assertIn("Unsupported file type", p1.stderr)

            p2 = subprocess.run(
                [str(BIN_FORMNOTE), "view", str(tmp / "missing.stl"), "--no-open"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(p2.returncode, 0)
            self.assertIn("File not found", p2.stderr)

            p3 = subprocess.run(
                [str(BIN_FORMNOTE), "view", str(good), "--host", "0.0.0.0", "--no-open"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(p3.returncode, 0)
            self.assertIn("loopback", p3.stderr.lower())

    def test_plan_passthrough_lossless(self) -> None:
        direct_help = subprocess.run(
            [sys.executable, "-I", str(PLAN_PY), "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(direct_help.returncode, 0)

        # --help must be forwarded losslessly to plan.py, not swallowed by formnote_cli.py
        help_proc = subprocess.run(
            [str(BIN_FORMNOTE), "plan", "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(help_proc.returncode, 0, msg=help_proc.stderr)
        self.assertEqual(help_proc.stdout, direct_help.stdout)
        self.assertIn("--baseline", help_proc.stdout)

        # Unknown flag must preserve exact nonzero exit code
        direct_bad = subprocess.run(
            [sys.executable, "-I", str(PLAN_PY), "--definitely-invalid-flag"],
            capture_output=True,
            text=True,
            check=False,
        )
        fwd_bad = subprocess.run(
            [str(BIN_FORMNOTE), "plan", "--definitely-invalid-flag"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(direct_bad.returncode, 0)
        self.assertEqual(fwd_bad.returncode, direct_bad.returncode)

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            rev = tmp / "review.json"
            base = tmp / "candidate.json"
            rev.write_bytes(_make_valid_review_json("assembly_v1.stl"))
            base.write_bytes(_make_valid_review_json("assembly_v2.stl"))

            ok_proc = subprocess.run(
                [str(BIN_FORMNOTE), "plan", str(rev), "--baseline", str(base)],
                cwd=tmpdir,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(ok_proc.returncode, 0, msg=ok_proc.stderr)
            out_json = json.loads(ok_proc.stdout)
            self.assertEqual(out_json["schema"], "formnote-plan/1")
            self.assertIn("Note: Candidate baseline filename differs", ok_proc.stderr)

            # Mismatched baseline must preserve exit code 2
            bad_base = tmp / "bad_base.json"
            bad_payload = json.loads(_make_valid_review_json("bad.stl").decode("utf-8"))
            bad_payload["modelKey"] = "ffffffff"
            bad_base.write_text(json.dumps(bad_payload), encoding="utf-8")

            fail_proc = subprocess.run(
                [str(BIN_FORMNOTE), "plan", str(rev), "--baseline", str(bad_base)],
                cwd=tmpdir,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(fail_proc.returncode, 2)

    def test_serve_subcommand_foreground(self) -> None:
        port = _find_free_port()
        proc = subprocess.Popen(
            [str(BIN_FORMNOTE), "serve", "--port", str(port), "--quiet"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            deadline = time.monotonic() + 5.0
            ok = False
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    self.fail(f"formnote serve exited early: {proc.stderr.read() if proc.stderr else ''}")
                st, _, raw = _http_request(f"http://127.0.0.1:{port}/api/health") if _port_open(port) else (0, {}, b"")
                if st == 200:
                    data = json.loads(raw.decode("utf-8"))
                    self.assertEqual(data["status"], "ok")
                    ok = True
                    break
                time.sleep(0.05)
            self.assertTrue(ok, "formnote serve did not become healthy in time")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
            if proc.stdout:
                proc.stdout.close()
            if proc.stderr:
                proc.stderr.close()

    def test_isolated_python_mode_compatibility(self) -> None:
        p1 = subprocess.run(
            [sys.executable, "-I", str(SERVER_PY), "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(p1.returncode, 0, msg=p1.stderr)
        p2 = subprocess.run(
            [sys.executable, "-I", str(CLI_PY), "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(p2.returncode, 0, msg=p2.stderr)


if __name__ == "__main__":
    unittest.main()
