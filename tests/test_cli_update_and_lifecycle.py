#!/usr/bin/env python3
"""Tests for FormNote gateway graceful shutdown, stop/restart, version auto-restart, and CLI update.

Pure Python 3 standard library; compatible with ``python3 -I`` and 100% offline
(uses local temporary bare Git repositories for update tests).
"""

from __future__ import annotations

import http.client
import importlib.util
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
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


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["GIT_AUTHOR_NAME"] = "FormNote Test"
    env["GIT_AUTHOR_EMAIL"] = "test@local"
    env["GIT_COMMITTER_NAME"] = "FormNote Test"
    env["GIT_COMMITTER_EMAIL"] = "test@local"
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


class TestShutdownEndpointSecurity(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.srv = _load_module("formnote_srv_shutdown_test", SERVER_PY)

    def test_non_loopback_shutdown_rejected_403(self) -> None:
        class _FakeServer:
            server_address = ("0.0.0.0", 18765)
            session_registry = self.srv.SessionRegistry()

        handler = self.srv.NoCacheStaticRequestHandler.__new__(
            self.srv.NoCacheStaticRequestHandler
        )
        handler._quiet = True
        handler._registry = _FakeServer.session_registry
        handler._version = "v1.3.0"
        handler.directory = str(ROOT)
        handler.server = _FakeServer()
        handler.client_address = ("192.168.1.99", 50000)
        handler.path = "/api/shutdown"
        handler.request_version = "HTTP/1.1"
        handler.requestline = "POST /api/shutdown HTTP/1.1"
        handler.command = "POST"
        handler.headers = {"X-FormNote-Control": "shutdown"}
        handler.rfile = io.BytesIO(b"")
        out = io.BytesIO()
        handler.wfile = out
        handler._headers_buffer = []
        handler.do_POST()
        raw = out.getvalue().decode("utf-8")
        head, _, body = raw.partition("\r\n\r\n")
        status = int(head.splitlines()[0].split()[1])
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(body)["error"], "loopback_only")

    def test_shutdown_guards_and_graceful_stop(self) -> None:
        server = self.srv.create_server(host="127.0.0.1", port=0, quiet=True)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            # GET is rejected with 405
            st, _, raw = _http_request(port, "GET", "/api/shutdown")
            self.assertEqual(st, 405)
            self.assertEqual(json.loads(raw)["error"], "method_not_allowed")

            # Missing control header is rejected with 403
            st, _, raw = _http_request(port, "POST", "/api/shutdown", body=b"")
            self.assertEqual(st, 403)
            self.assertEqual(json.loads(raw)["error"], "forbidden_control")

            # Cross-origin browser request with Origin header is rejected with 403
            st, _, raw = _http_request(
                port,
                "POST",
                "/api/shutdown",
                body=b"",
                headers={
                    "Origin": "http://evil.example",
                    "X-FormNote-Control": "shutdown",
                },
            )
            self.assertEqual(st, 403)
            self.assertEqual(json.loads(raw)["error"], "forbidden_origin")

            # Valid loopback CLI shutdown succeeds and terminates serve_forever
            st, _, raw = _http_request(
                port,
                "POST",
                "/api/shutdown",
                body=b"",
                headers={"X-FormNote-Control": "shutdown"},
            )
            self.assertEqual(st, 200)
            payload = json.loads(raw)
            self.assertEqual(payload["status"], "stopping")
            self.assertEqual(payload["service"], "formnote")
            thread.join(timeout=3.0)
            self.assertFalse(thread.is_alive())
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3.0)


class TestCLILifecycleAndVersionRestart(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cli = _load_module("formnote_cli_lifecycle_test", CLI_PY)

    def _run_bin(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(BIN_FORMNOTE), *args],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_stop_and_restart_subcommands(self) -> None:
        port = _find_free_port()
        try:
            # Stop when not running succeeds cleanly
            res0 = self._run_bin("stop", "--port", str(port))
            self.assertEqual(res0.returncode, 0, res0.stderr)
            self.assertIn("not running", res0.stdout.lower())

            # Restart starts daemon when stopped
            res1 = self._run_bin("restart", "--port", str(port))
            self.assertEqual(res1.returncode, 0, res1.stderr)
            st1 = self._run_bin("status", "--port", str(port), "--json")
            self.assertEqual(st1.returncode, 0, st1.stderr)
            h1 = json.loads(st1.stdout)
            pid1 = h1["pid"]

            # Restart replaces running PID cleanly
            res2 = self._run_bin("restart", "--port", str(port))
            self.assertEqual(res2.returncode, 0, res2.stderr)
            st2 = self._run_bin("status", "--port", str(port), "--json")
            self.assertEqual(st2.returncode, 0, st2.stderr)
            h2 = json.loads(st2.stdout)
            self.assertNotEqual(h2["pid"], pid1)

            # Stop shuts down running daemon
            res3 = self._run_bin("stop", "--port", str(port))
            self.assertEqual(res3.returncode, 0, res3.stderr)
            self.assertIn("Stopped FormNote server", res3.stdout)

            st3 = self._run_bin("status", "--port", str(port), "--json")
            self.assertNotEqual(st3.returncode, 0)
            self.assertEqual(json.loads(st3.stdout)["status"], "stopped")
        finally:
            try:
                self.cli.stop_server("127.0.0.1", port)
            except Exception:
                pass

    def test_version_mismatch_triggers_auto_restart(self) -> None:
        port = _find_free_port()
        with tempfile.TemporaryDirectory() as tmpdir:
            old_dir = Path(tmpdir) / "old_repo"
            old_dir.mkdir()
            shutil.copy2(SERVER_PY, old_dir / "server.py")
            (old_dir / "VERSION").write_text("v0.9.0\n", encoding="utf-8")

            proc = self.cli.start_daemon_server(
                "127.0.0.1",
                port,
                server_script=old_dir / "server.py",
            )
            try:
                # Wait for old v0.9.0 server to come up
                deadline = time.monotonic() + 5.0
                old_health = None
                while time.monotonic() < deadline:
                    old_health, _ = self.cli.probe_health("127.0.0.1", port, timeout=0.5)
                    if old_health is not None:
                        break
                    time.sleep(0.05)
                self.assertIsNotNone(old_health)
                assert old_health is not None
                self.assertEqual(old_health["version"], "v0.9.0")
                old_pid = old_health["pid"]

                # ensure_server_running with local repo version detects mismatch and restarts
                stderr_buf = io.StringIO()
                with redirect_stderr(stderr_buf):
                    new_health = self.cli.ensure_server_running("127.0.0.1", port)

                self.assertIn("version mismatch", stderr_buf.getvalue())
                self.assertEqual(new_health["version"], self.cli.read_version())
                self.assertNotEqual(new_health["pid"], old_pid)
            finally:
                try:
                    self.cli.stop_server("127.0.0.1", port)
                except Exception:
                    pass
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=3)


class TestCLIUpdateOfflineGit(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cli = _load_module("formnote_cli_update_test", CLI_PY)

    def _setup_local_git_pair(self, tmp: Path) -> Tuple[Path, Path, Path]:
        """Create a local bare remote, an upstream worktree, and a cloned install dir."""
        bare = tmp / "remote.git"
        upstream = tmp / "upstream"
        installed = tmp / "installed"

        self.assertEqual(_git(tmp, "init", "--bare", "-b", "main", str(bare)).returncode, 0)
        upstream.mkdir()
        self.assertEqual(_git(upstream, "init", "-b", "main").returncode, 0)
        shutil.copy2(SERVER_PY, upstream / "server.py")
        (upstream / "VERSION").write_text("v1.2.0\n", encoding="utf-8")
        self.assertEqual(_git(upstream, "add", "server.py", "VERSION").returncode, 0)
        self.assertEqual(_git(upstream, "commit", "-m", "initial v1.2.0").returncode, 0)
        self.assertEqual(_git(upstream, "remote", "add", "origin", str(bare)).returncode, 0)
        self.assertEqual(_git(upstream, "push", "-u", "origin", "main").returncode, 0)

        clone_res = _git(tmp, "clone", str(bare), str(installed))
        self.assertEqual(clone_res.returncode, 0, clone_res.stderr)
        return bare, upstream, installed

    def test_update_check_dirty_guard_and_ff_with_server_restart(self) -> None:
        port = _find_free_port()
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            _, upstream, installed = self._setup_local_git_pair(tmp)

            # 1. Start v1.2.0 server from installed dir
            proc = self.cli.start_daemon_server(
                "127.0.0.1",
                port,
                server_script=installed / "server.py",
            )
            try:
                deadline = time.monotonic() + 5.0
                h_before = None
                while time.monotonic() < deadline:
                    h_before, _ = self.cli.probe_health("127.0.0.1", port, timeout=0.5)
                    if h_before is not None:
                        break
                    time.sleep(0.05)
                self.assertIsNotNone(h_before)
                assert h_before is not None
                self.assertEqual(h_before["version"], "v1.2.0")
                old_pid = h_before["pid"]

                # 2. Check when up-to-date
                out = io.StringIO()
                with redirect_stdout(out):
                    rc = self.cli.cmd_update(["--check", "--port", str(port)], repo_root=installed)
                self.assertEqual(rc, 0)
                self.assertIn("up to date", out.getvalue())

                # 3. Push a new v1.3.0 commit to upstream bare repo
                (upstream / "VERSION").write_text("v1.3.0\n", encoding="utf-8")
                self.assertEqual(_git(upstream, "add", "VERSION").returncode, 0)
                self.assertEqual(_git(upstream, "commit", "-m", "bump to v1.3.0").returncode, 0)
                self.assertEqual(_git(upstream, "push", "origin", "main").returncode, 0)

                # 4. --check reports 1 commit behind without modifying installed VERSION
                out = io.StringIO()
                with redirect_stdout(out):
                    rc = self.cli.cmd_update(["--check", "--port", str(port)], repo_root=installed)
                self.assertEqual(rc, 0)
                self.assertIn("1 commit(s) behind", out.getvalue())
                self.assertEqual((installed / "VERSION").read_text(encoding="utf-8").strip(), "v1.2.0")

                # 5. Dirty working tree is rejected with exit code 2
                (installed / "untracked.tmp").write_text("dirty", encoding="utf-8")
                err = io.StringIO()
                with redirect_stderr(err):
                    rc = self.cli.cmd_update(["--port", str(port)], repo_root=installed)
                self.assertEqual(rc, 2)
                self.assertIn("uncommitted changes", err.getvalue())
                (installed / "untracked.tmp").unlink()

                # 6. Clean update pulls v1.3.0 and auto-restarts running server
                out = io.StringIO()
                err = io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    rc = self.cli.cmd_update(["--port", str(port)], repo_root=installed)
                self.assertEqual(rc, 0, err.getvalue())
                self.assertIn("Updated FormNote: v1.2.0", out.getvalue())
                self.assertIn("-> v1.3.0", out.getvalue())
                self.assertIn("Restarted FormNote server", out.getvalue())

                h_after, _ = self.cli.probe_health("127.0.0.1", port, timeout=1.0)
                self.assertIsNotNone(h_after)
                assert h_after is not None
                self.assertEqual(h_after["version"], "v1.3.0")
                self.assertNotEqual(h_after["pid"], old_pid)
            finally:
                try:
                    self.cli.stop_server("127.0.0.1", port)
                except Exception:
                    pass
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=3)

    def test_update_refuses_non_git_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            err = io.StringIO()
            with redirect_stderr(err):
                rc = self.cli.cmd_update([], repo_root=Path(tmpdir))
            self.assertEqual(rc, 2)
            self.assertIn("not a Git repository", err.getvalue())


if __name__ == "__main__":
    unittest.main()
