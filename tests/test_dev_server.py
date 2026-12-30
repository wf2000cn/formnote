#!/usr/bin/env python3
"""Unit and integration tests for FormNote static preview server (server.py & start.sh).

Pure Python standard library; compatible with ``python3 -I``.
"""

from __future__ import annotations

import importlib.util
import os
import socket
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVER_PY = ROOT / "server.py"
START_SH = ROOT / "start.sh"


def _load_server_module():
    spec = importlib.util.spec_from_file_location("formnote_dev_server", SERVER_PY)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class TestDevServerConfig(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _load_server_module()

    def test_defaults(self) -> None:
        args = self.mod.parse_args([], env={})
        self.assertEqual(args.host, "127.0.0.1")
        self.assertEqual(args.port, 18765)

    def test_port_env_override(self) -> None:
        args = self.mod.parse_args([], env={"PORT": "19876"})
        self.assertEqual(args.host, "127.0.0.1")
        self.assertEqual(args.port, 19876)

    def test_cli_overrides_env_and_default_host(self) -> None:
        args = self.mod.parse_args(
            ["--host", "0.0.0.0", "--port", "20001"],
            env={"PORT": "19876"},
        )
        self.assertEqual(args.host, "0.0.0.0")
        self.assertEqual(args.port, 20001)

    def test_invalid_port_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self.mod.resolve_port(cli_port=None, env={"PORT": "not-a-port"})
        with self.assertRaises(ValueError):
            self.mod.resolve_port(cli_port=70000, env={})
        with self.assertRaises(ValueError):
            self.mod.resolve_port(cli_port=-1, env={})

    def test_no_package_json_created(self) -> None:
        self.assertFalse((ROOT / "package.json").exists())


class TestDevServerHTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _load_server_module()
        cls.server = cls.mod.create_server(host="127.0.0.1", port=0, quiet=True)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=3)

    def test_serves_root_index_with_no_store(self) -> None:
        url = f"http://127.0.0.1:{self.port}/"
        with urllib.request.urlopen(url, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers.get("Cache-Control"), "no-store")
            body = resp.read()
            self.assertEqual(body, (ROOT / "index.html").read_bytes())

    def test_serves_vendor_asset_with_no_store(self) -> None:
        url = f"http://127.0.0.1:{self.port}/vendor/solid-tools.js"
        with urllib.request.urlopen(url, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers.get("Cache-Control"), "no-store")
            body = resp.read()
            self.assertEqual(body, (ROOT / "vendor" / "solid-tools.js").read_bytes())

    def test_404_also_has_no_store(self) -> None:
        url = f"http://127.0.0.1:{self.port}/does-not-exist-formnote.txt"
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(url, timeout=5)
        try:
            self.assertEqual(ctx.exception.code, 404)
            self.assertEqual(ctx.exception.headers.get("Cache-Control"), "no-store")
        finally:
            ctx.exception.close()


class TestStartScript(unittest.TestCase):
    def test_start_sh_executable_and_serves_from_any_cwd(self) -> None:
        self.assertTrue(START_SH.is_file(), "start.sh must exist")
        self.assertTrue(os.access(START_SH, os.X_OK), "start.sh must be executable")

        port = _find_free_port()
        env = os.environ.copy()
        env["PORT"] = str(port)

        with tempfile.TemporaryDirectory() as tmpdir:
            proc = subprocess.Popen(
                [str(START_SH), "--quiet"],
                cwd=tmpdir,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                url = f"http://127.0.0.1:{port}/index.html"
                deadline = time.monotonic() + 5.0
                last_err: Exception | None = None
                while time.monotonic() < deadline:
                    if proc.poll() is not None:
                        stderr = proc.stderr.read() if proc.stderr else ""
                        self.fail(f"start.sh exited prematurely ({proc.returncode}): {stderr}")
                    try:
                        with urllib.request.urlopen(url, timeout=1) as resp:
                            self.assertEqual(resp.status, 200)
                            self.assertEqual(resp.headers.get("Cache-Control"), "no-store")
                            self.assertEqual(resp.read(), (ROOT / "index.html").read_bytes())
                            last_err = None
                            break
                    except Exception as exc:  # noqa: BLE001
                        last_err = exc
                        time.sleep(0.1)
                if last_err is not None:
                    self.fail(f"Failed to connect to start.sh server: {last_err}")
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
