#!/usr/bin/env python3
"""Comprehensive tests for FormNote session gateway (server.py) and global CLI.

Pure Python standard library; compatible with ``python3 -I``.
Covers Seam 6 (loopback-only API, bounded session whitelist, path traversal
defense, file size caps) and Seam 7 (bin/formnote & scripts/formnote_cli.py
subcommands: view, plan, status, serve).
"""

from __future__ import annotations

import http.client
import importlib.util
import io
import json
import os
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
from typing import Dict, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
SERVER_PY = ROOT / "server.py"
CLI_PY = ROOT / "scripts" / "formnote_cli.py"
BIN_FORMNOTE = ROOT / "bin" / "formnote"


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


def _make_minimal_binary_stl(label: bytes = b"formnote-test") -> bytes:
    """Build a valid 1-triangle binary STL (80-byte header + 4-byte count + 50 bytes)."""
    header = (label + b" " * 80)[:80]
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


def _http_request(
    port: int,
    method: str,
    path: str,
    body: Optional[bytes] = None,
    headers: Optional[Dict[str, str]] = None,
) -> Tuple[int, Dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        req_headers = dict(headers or {})
        if body is not None and "Content-Length" not in req_headers:
            req_headers["Content-Length"] = str(len(body))
        conn.request(method, path, body=body, headers=req_headers)
        resp = conn.getresponse()
        raw = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, resp_headers, raw
    finally:
        conn.close()


def _terminate_pid(pid: int) -> None:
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


class TestLoopbackAndRegistryUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.srv = _load_module("formnote_server_unit", SERVER_PY)

    def test_is_loopback_address(self) -> None:
        for ok in ("127.0.0.1", "127.0.0.42", "::1", "::ffff:127.0.0.1"):
            self.assertTrue(self.srv.is_loopback_address(ok), f"Expected loopback: {ok}")
        for bad in (
            "0.0.0.0",
            "192.168.1.10",
            "10.0.0.1",
            "8.8.8.8",
            "2001:db8::1",
            "::ffff:192.168.1.10",
            "",
            None,
            "localhost",
        ):
            self.assertFalse(self.srv.is_loopback_address(bad), f"Expected non-loopback: {bad}")

    def test_non_loopback_peer_rejected_with_403(self) -> None:
        class _FakeServer:
            server_address = ("0.0.0.0", 18765)
            session_registry = self.srv.SessionRegistry()

        def _invoke(method: str, path: str, client_ip: str) -> Tuple[int, dict]:
            handler = self.srv.NoCacheStaticRequestHandler.__new__(
                self.srv.NoCacheStaticRequestHandler
            )
            handler._quiet = True
            handler._registry = _FakeServer.session_registry
            handler._version = "v1.2.0"
            handler.directory = str(ROOT)
            handler.server = _FakeServer()
            handler.client_address = (client_ip, 51234)
            handler.path = path
            handler.request_version = "HTTP/1.1"
            handler.requestline = f"{method} {path} HTTP/1.1"
            handler.command = method
            handler.headers = {}
            handler.rfile = io.BytesIO(b"")
            out = io.BytesIO()
            handler.wfile = out
            handler._headers_buffer = []
            if method == "GET":
                handler.do_GET()
            elif method == "POST":
                handler.do_POST()
            raw = out.getvalue().decode("utf-8")
            head, _, body = raw.partition("\r\n\r\n")
            status = int(head.splitlines()[0].split()[1])
            self.assertIn("Cache-Control: no-store", head)
            return status, json.loads(body)

        for method, path in (
            ("GET", "/api/health"),
            ("POST", "/api/sessions"),
            ("GET", "/api/sessions/abc123"),
            ("GET", "/api/sessions/abc123/files/0"),
        ):
            status, payload = _invoke(method, path, "192.168.1.88")
            self.assertEqual(status, 403)
            self.assertEqual(payload["error"], "loopback_only")

    def test_bounded_registry_eviction_and_max_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            stl_path = Path(tmpdir) / "part.stl"
            stl_path.write_bytes(_make_minimal_binary_stl())

            reg = self.srv.SessionRegistry(max_sessions=3, max_session_files=2)
            s1 = reg.create_session([str(stl_path)])["sid"]
            s2 = reg.create_session([str(stl_path)])["sid"]
            s3 = reg.create_session([str(stl_path)])["sid"]
            self.assertEqual(reg.count(), 3)

            s4 = reg.create_session([str(stl_path)])["sid"]
            self.assertEqual(reg.count(), 3)
            self.assertIsNone(reg.get_session(s1))
            self.assertIsNotNone(reg.get_session(s2))
            self.assertIsNotNone(reg.get_session(s3))
            self.assertIsNotNone(reg.get_session(s4))

            with self.assertRaises(self.srv.SessionError) as ctx:
                reg.create_session([str(stl_path), str(stl_path), str(stl_path)])
            self.assertEqual(ctx.exception.status, 400)
            self.assertEqual(ctx.exception.error, "too_many_files")


class TestSessionGatewayHTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.srv = _load_module("formnote_server_http", SERVER_PY)
        cls.registry = cls.srv.SessionRegistry(max_stl_bytes=64 * 1024)
        cls.server = cls.srv.create_server(
            host="127.0.0.1",
            port=0,
            quiet=True,
            registry=cls.registry,
        )
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=3)

    def test_health_endpoint(self) -> None:
        status, headers, raw = _http_request(self.port, "GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("cache-control"), "no-store")
        self.assertEqual(headers.get("content-type"), "application/json; charset=utf-8")
        data = json.loads(raw.decode("utf-8"))
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["service"], "formnote")
        self.assertEqual(data["version"], (ROOT / "VERSION").read_text(encoding="utf-8").strip())
        self.assertEqual(data["port"], self.port)
        self.assertIsInstance(data["pid"], int)
        self.assertIsInstance(data["sessions"], int)

    def test_multi_stl_and_json_session_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            stl_a = Path(tmpdir) / "alpha.stl"
            stl_b = Path(tmpdir) / "beta.STL"
            review_json = Path(tmpdir) / "review.json"
            stl_a_bytes = _make_minimal_binary_stl(b"alpha")
            stl_b_bytes = _make_minimal_binary_stl(b"beta")
            review_bytes = json.dumps({"schema": "cad-review/2", "notes": []}).encode("utf-8")
            stl_a.write_bytes(stl_a_bytes)
            stl_b.write_bytes(stl_b_bytes)
            review_json.write_bytes(review_bytes)

            req_body = json.dumps(
                {
                    "files": [str(stl_a), str(stl_b), str(review_json)],
                    "title": "Demo Assembly",
                }
            ).encode("utf-8")
            status, headers, raw = _http_request(
                self.port,
                "POST",
                "/api/sessions",
                body=req_body,
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(status, 201)
            self.assertEqual(headers.get("cache-control"), "no-store")
            text = raw.decode("utf-8")
            # Must NEVER leak host absolute directory paths
            self.assertNotIn(tmpdir, text)

            session = json.loads(text)
            sid = session["sid"]
            self.assertRegex(sid, r"^[A-Za-z0-9_-]{1,64}$")
            self.assertEqual(session["urlPath"], f"/?session={sid}")
            self.assertEqual(session["title"], "Demo Assembly")
            self.assertEqual([f["name"] for f in session["files"]], ["alpha.stl", "beta.STL", "review.json"])
            self.assertEqual([f["kind"] for f in session["files"]], ["stl", "stl", "json"])

            # GET /api/sessions/<sid>
            st2, h2, r2 = _http_request(self.port, "GET", f"/api/sessions/{sid}")
            self.assertEqual(st2, 200)
            self.assertEqual(h2.get("cache-control"), "no-store")
            self.assertEqual(json.loads(r2.decode("utf-8")), session)

            # GET /?session=<sid> serves index.html with no-store
            st_idx, h_idx, r_idx = _http_request(self.port, "GET", f"/?session={sid}")
            self.assertEqual(st_idx, 200)
            self.assertEqual(h_idx.get("cache-control"), "no-store")
            self.assertEqual(r_idx, (ROOT / "index.html").read_bytes())

            # Stream registered files
            for idx, (expected_bytes, expected_ct) in enumerate(
                [
                    (stl_a_bytes, "model/stl"),
                    (stl_b_bytes, "model/stl"),
                    (review_bytes, "application/json; charset=utf-8"),
                ]
            ):
                sf_status, sf_headers, sf_raw = _http_request(
                    self.port, "GET", f"/api/sessions/{sid}/files/{idx}"
                )
                self.assertEqual(sf_status, 200)
                self.assertEqual(sf_headers.get("cache-control"), "no-store")
                self.assertEqual(sf_headers.get("x-content-type-options"), "nosniff")
                self.assertEqual(sf_headers.get("content-type"), expected_ct)
                self.assertEqual(sf_raw, expected_bytes)

            # Delete file after registration -> 410 Gone
            stl_a.unlink()
            gone_status, gone_headers, gone_raw = _http_request(
                self.port, "GET", f"/api/sessions/{sid}/files/0"
            )
            self.assertEqual(gone_status, 410)
            self.assertEqual(gone_headers.get("cache-control"), "no-store")
            self.assertEqual(json.loads(gone_raw.decode("utf-8"))["error"], "file_gone")

    def test_whitelist_size_and_traversal_defenses(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            valid_stl = Path(tmpdir) / "ok.stl"
            valid_stl.write_bytes(_make_minimal_binary_stl())
            bad_txt = Path(tmpdir) / "secret.txt"
            bad_txt.write_text("do not expose", encoding="utf-8")
            big_json = Path(tmpdir) / "huge.json"
            big_json.write_bytes(b" " * (8 * 1024 * 1024 + 16))
            big_stl = Path(tmpdir) / "huge.stl"
            big_stl.write_bytes(b"\x00" * (64 * 1024 + 16))

            before_count = self.registry.count()

            # Unsupported extension
            st, _, raw = _http_request(
                self.port,
                "POST",
                "/api/sessions",
                body=json.dumps({"files": [str(bad_txt)]}).encode("utf-8"),
            )
            self.assertEqual(st, 400)
            self.assertEqual(json.loads(raw)["error"], "unsupported_file_type")

            # Atomic validation: mix of valid + invalid must not create session
            st, _, _ = _http_request(
                self.port,
                "POST",
                "/api/sessions",
                body=json.dumps({"files": [str(valid_stl), str(bad_txt)]}).encode("utf-8"),
            )
            self.assertEqual(st, 400)
            self.assertEqual(self.registry.count(), before_count)

            # Missing file -> 404
            st, _, raw = _http_request(
                self.port,
                "POST",
                "/api/sessions",
                body=json.dumps({"files": [str(Path(tmpdir) / "missing.stl")]}).encode("utf-8"),
            )
            self.assertEqual(st, 404)
            self.assertEqual(json.loads(raw)["error"], "file_not_found")

            # Directory -> 400
            st, _, raw = _http_request(
                self.port,
                "POST",
                "/api/sessions",
                body=json.dumps({"files": [tmpdir]}).encode("utf-8"),
            )
            self.assertEqual(st, 400)
            self.assertEqual(json.loads(raw)["error"], "not_regular_file")

            # > 8 MiB JSON -> 413
            st, _, raw = _http_request(
                self.port,
                "POST",
                "/api/sessions",
                body=json.dumps({"files": [str(big_json)]}).encode("utf-8"),
            )
            self.assertEqual(st, 413)
            self.assertEqual(json.loads(raw)["error"], "file_too_large")

            # > STL cap -> 413
            st, _, raw = _http_request(
                self.port,
                "POST",
                "/api/sessions",
                body=json.dumps({"files": [str(big_stl)]}).encode("utf-8"),
            )
            self.assertEqual(st, 413)
            self.assertEqual(json.loads(raw)["error"], "file_too_large")

            # Request body > 1 MiB -> 413
            st, _, raw = _http_request(
                self.port,
                "POST",
                "/api/sessions",
                body=b"{}",
                headers={"Content-Length": str(1024 * 1024 + 10)},
            )
            self.assertEqual(st, 413)
            self.assertEqual(json.loads(raw)["error"], "payload_too_large")

            # Traversal & malformed paths
            for bad_url in (
                "/api/sessions/../health",
                "/api/sessions/abc/files/../../etc/passwd",
                "/api/sessions/abc/files/%2e%2e%2findex.html",
                "/api/sessions/abc/files/-1",
                "/api/sessions/abc/files/notanint",
                "/api/sessions/bad$sid",
            ):
                st, hdrs, _ = _http_request(self.port, "GET", bad_url)
                self.assertEqual(st, 400, f"Expected 400 for {bad_url}, got {st}")
                self.assertEqual(hdrs.get("cache-control"), "no-store")

            # Unregistered session -> 404
            st, _, _ = _http_request(self.port, "GET", "/api/sessions/nonexistent_sid_123")
            self.assertEqual(st, 404)
            st, _, _ = _http_request(self.port, "GET", "/api/sessions/nonexistent_sid_123/files/0")
            self.assertEqual(st, 404)

            # Static path traversal -> 403
            st, hdrs, _ = _http_request(self.port, "GET", "/..%2f..%2fetc/passwd")
            self.assertEqual(st, 403)
            self.assertEqual(hdrs.get("cache-control"), "no-store")


class TestFormNoteCLI(unittest.TestCase):
    def test_bin_formnote_executable_and_symlink_resolution(self) -> None:
        self.assertTrue(BIN_FORMNOTE.is_file(), "bin/formnote must exist")
        self.assertTrue(os.access(BIN_FORMNOTE, os.X_OK), "bin/formnote must be executable")
        self.assertTrue(CLI_PY.is_file(), "scripts/formnote_cli.py must exist")

        with tempfile.TemporaryDirectory() as tmpdir:
            link_path = Path(tmpdir) / "formnote"
            os.symlink(BIN_FORMNOTE, link_path)
            proc = subprocess.run(
                [str(link_path), "plan", "--help"],
                cwd=tmpdir,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("--baseline", proc.stdout)

    def test_plan_passthrough_preserves_exit_code(self) -> None:
        proc = subprocess.run(
            [str(BIN_FORMNOTE), "plan", "/nonexistent/review-file-does-not-exist.json"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(proc.returncode, 2)

    def test_view_autostart_reuse_status_and_headless(self) -> None:
        port = _find_free_port()
        daemon_pid: Optional[int] = None
        with tempfile.TemporaryDirectory() as tmpdir:
            stl_1 = Path(tmpdir) / "part_a.stl"
            stl_2 = Path(tmpdir) / "part_b.stl"
            review = Path(tmpdir) / "review.json"
            stl_1.write_bytes(_make_minimal_binary_stl(b"part_a"))
            stl_2.write_bytes(_make_minimal_binary_stl(b"part_b"))
            review.write_text('{"schema":"cad-review/2"}', encoding="utf-8")

            # Clean env without GUI display variables
            env = {
                k: v
                for k, v in os.environ.items()
                if k not in ("DISPLAY", "WAYLAND_DISPLAY", "BROWSER", "PORT")
            }

            try:
                # 1. status reports stopped before view
                st_before = subprocess.run(
                    [str(BIN_FORMNOTE), "status", "--port", str(port), "--json"],
                    cwd=tmpdir,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(st_before.returncode, 1)
                self.assertEqual(json.loads(st_before.stdout)["status"], "stopped")

                # 2. first `formnote view --no-open` auto-starts daemon & registers session
                v1 = subprocess.run(
                    [
                        str(BIN_FORMNOTE),
                        "view",
                        str(stl_1),
                        str(stl_2),
                        str(review),
                        "--port",
                        str(port),
                        "--no-open",
                    ],
                    cwd=tmpdir,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                self.assertEqual(v1.returncode, 0, v1.stderr)
                url1 = v1.stdout.strip()
                self.assertTrue(
                    url1.startswith(f"http://127.0.0.1:{port}/?session="),
                    f"Unexpected URL: {url1!r}",
                )

                # 3. status now reports running with PID & 1 session
                st_after = subprocess.run(
                    [str(BIN_FORMNOTE), "status", "--port", str(port), "--json"],
                    cwd=tmpdir,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(st_after.returncode, 0, st_after.stderr)
                health1 = json.loads(st_after.stdout)
                self.assertEqual(health1["status"], "ok")
                self.assertEqual(health1["sessions"], 1)
                daemon_pid = int(health1["pid"])

                # 4. verify session files are served through gateway
                sid1 = urllib.parse.parse_qs(urllib.parse.urlsplit(url1).query)["session"][0]
                code, _, raw_meta = _http_request(port, "GET", f"/api/sessions/{sid1}")
                self.assertEqual(code, 200)
                meta1 = json.loads(raw_meta.decode("utf-8"))
                self.assertEqual(len(meta1["files"]), 3)
                code_f0, _, raw_f0 = _http_request(port, "GET", f"/api/sessions/{sid1}/files/0")
                self.assertEqual(code_f0, 200)
                self.assertEqual(raw_f0, stl_1.read_bytes())

                # 5. second `formnote view` (headless, without --no-open) reuses SAME daemon PID
                v2 = subprocess.run(
                    [str(BIN_FORMNOTE), "view", str(stl_1), "--port", str(port)],
                    cwd=tmpdir,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                self.assertEqual(v2.returncode, 0, v2.stderr)
                url2 = v2.stdout.strip()
                self.assertTrue(url2.startswith(f"http://127.0.0.1:{port}/?session="))
                self.assertNotEqual(url1, url2)

                st_after2 = subprocess.run(
                    [str(BIN_FORMNOTE), "status", "--port", str(port), "--json"],
                    cwd=tmpdir,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(st_after2.returncode, 0)
                health2 = json.loads(st_after2.stdout)
                self.assertEqual(health2["pid"], daemon_pid)
                self.assertEqual(health2["sessions"], 2)

                # 6. view rejects invalid file cleanly with exit code 2
                bad_v = subprocess.run(
                    [str(BIN_FORMNOTE), "view", str(Path(tmpdir) / "nope.stl"), "--port", str(port), "--no-open"],
                    cwd=tmpdir,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(bad_v.returncode, 2)
                self.assertIn("File not found", bad_v.stderr)
            finally:
                if daemon_pid is not None:
                    _terminate_pid(daemon_pid)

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
            healthy = False
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    err = proc.stderr.read() if proc.stderr else ""
                    self.fail(f"formnote serve exited early ({proc.returncode}): {err}")
                try:
                    code, _, raw = _http_request(port, "GET", "/api/health")
                    if code == 200 and json.loads(raw.decode("utf-8"))["service"] == "formnote":
                        healthy = True
                        break
                except OSError:
                    time.sleep(0.05)
            self.assertTrue(healthy, "formnote serve did not become healthy in time")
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


if __name__ == "__main__":
    unittest.main()
