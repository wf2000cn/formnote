#!/usr/bin/env python3
"""Cross-platform end-to-end acceptance verifier for FormNote M4 full chain.

Pure Python 3 standard library; compatible with ``python3 -I`` (isolated mode).
Built-in real Binary STL, ASCII STL, and ``cad-review/2`` JSON fixtures.
All symlink installations, temporary STL/JSON fixtures, and local server instances
run inside isolated temporary directories and ephemeral loopback ports, leaving
host ``$HOME`` and default port 18765 untouched.

Verifies the complete lifecycle end-to-end in an isolated sandbox:
  1. Isolated ``install.sh`` symlink deployment (``FORMNOTE_BIN_DIR`` / ``FORMNOTE_SKILLS_DIR``),
     idempotent re-install, ``--check``, ``SKILL.md`` guidance, ``formnote --version``,
     and clean ``--uninstall`` (preserving unrelated files).
  2. Symlinked ``formnote view`` auto-starts the single-instance session gateway,
     generates a session URL, reuses the exact same server PID on subsequent calls,
     and streams Binary STL, ASCII STL, and ``cad-review/2`` JSON byte-for-byte
     with zero host-path leakage and ``Cache-Control: no-store``.
  3. Viewer verification:
     - HTTP/API contract: ``/`` default Demo ``['Jade', 'Amber']``, ``/?session=<sid>``,
       ``GET /api/health``, ``GET /api/sessions/<sid>``, and ``/vendor/solid-tools.js``.
     - Headless Chromium CDP verification (when Chrome/Chromium + Node are available):
       empty-param ``/`` renders ``['Jade', 'Amber']`` with zero ``/api/*`` calls,
       ``#brandLogo`` and ``#appVersion`` invariants hold, and (when Seam 6 viewer
       session auto-load is present or in strict runner mode) ``/?session=<sid>``
       auto-loads target STL models while invalid ``?session=<404>`` safely falls back
       to ``['Jade', 'Amber']``.
  4. Security boundary: loopback-only predicate check, unauthorized host path traversal
     and unwhitelisted access rejected with HTTP 403/404 (and 400/404 on session
     registration, non-zero on CLI) with zero host secret leakage.
  5. Symlinked ``formnote plan`` lossless forwarding (byte-identical to ``plan.py``),
     ``cad-review/2`` revision plan generation (arrows, targetDistance, boxes, annotations),
     ``--baseline`` filename decoupling notice, and ``modelKey`` mismatch blocking.
  6. SSOT & dual-end static asset SHA-256 consistency (all 4 root vs
     ``skill/formnote/assets/viewer/`` pairs), ``build_viewer.py``, and
     ``tests/verify_repo_contracts.py``.

Usage:
    python3 -I tests/verify_m4_e2e.py
    python3 -m unittest tests/verify_m4_e2e.py
    python3 -I tests/verify_m4_e2e.py --runner [--skip-browser]
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import importlib.util
import json
import math
import os
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = ROOT
INSTALL_SH = ROOT / "install.sh"
BIN_FORMNOTE = ROOT / "bin" / "formnote"
SERVER_PY = ROOT / "server.py"
CLI_SCRIPT = ROOT / "scripts" / "formnote_cli.py"
CLI_PY = CLI_SCRIPT
SKILL_DIR = ROOT / "skill" / "formnote"
PLAN_PY = SKILL_DIR / "scripts" / "plan.py"
BUILD_VIEWER_PY = ROOT / "build_viewer.py"
REPO_CONTRACTS_PY = ROOT / "tests" / "verify_repo_contracts.py"
SESSION_VIEWER_TEST_CJS = ROOT / "tests" / "session-viewer-autoload.test.cjs"
VERSION_FILE = ROOT / "VERSION"
INDEX_HTML = ROOT / "index.html"
SKILL_INDEX_HTML = SKILL_DIR / "assets" / "viewer" / "index.html"
SKILL_MD = SKILL_DIR / "SKILL.md"

SID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
DEFAULT_DEMO_RE = re.compile(r"^const DEFAULT=(\[.*\]);$", re.M)
APP_VERSION_RE = re.compile(r"<span\b[^>]*\bid=['\"]appVersion['\"][^>]*>(.*?)</span>", re.S)

SYNC_PAIRS: Tuple[Tuple[str, str], ...] = (
    ("index.html", "skill/formnote/assets/viewer/index.html"),
    ("vendor/solid-tools.js", "skill/formnote/assets/viewer/vendor/solid-tools.js"),
    ("vendor/three.min.js", "skill/formnote/assets/viewer/vendor/three.min.js"),
    ("vendor/three-LICENSE", "skill/formnote/assets/viewer/vendor/three-LICENSE"),
)

EXPECTED_DEFAULT_DEMO: List[str] = ["Jade", "Amber"]


def read_version(root: Path = ROOT) -> str:
    return (root / "VERSION").read_text(encoding="utf-8").strip()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_server_module():
    spec = importlib.util.spec_from_file_location("formnote_server_m4_e2e", SERVER_PY)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["formnote_server_m4_e2e"] = module
    spec.loader.exec_module(module)
    return module


def find_free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


_find_free_port = find_free_loopback_port


def is_port_open(port: int, host: str = "127.0.0.1") -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.25):
            return True
    except OSError:
        return False


def _box_triangles(
    size: Tuple[float, float, float],
    offset: Tuple[float, float, float],
) -> List[
    Tuple[
        Tuple[float, float, float],
        Tuple[float, float, float],
        Tuple[float, float, float],
        Tuple[float, float, float],
    ]
]:
    """Return 12 outward-oriented triangles (normal, v0, v1, v2) for a closed manifold box."""
    sx, sy, sz = size
    ox, oy, oz = offset
    hx, hy, hz = sx * 0.5, sy * 0.5, sz * 0.5
    v = [
        (ox - hx, oy - hy, oz - hz),
        (ox + hx, oy - hy, oz - hz),
        (ox + hx, oy + hy, oz - hz),
        (ox - hx, oy + hy, oz - hz),
        (ox - hx, oy - hy, oz + hz),
        (ox + hx, oy - hy, oz + hz),
        (ox + hx, oy + hy, oz + hz),
        (ox - hx, oy + hy, oz + hz),
    ]
    faces = [
        ((0.0, 0.0, -1.0), 0, 2, 1),
        ((0.0, 0.0, -1.0), 0, 3, 2),
        ((0.0, 0.0, 1.0), 4, 5, 6),
        ((0.0, 0.0, 1.0), 4, 6, 7),
        ((0.0, -1.0, 0.0), 0, 1, 5),
        ((0.0, -1.0, 0.0), 0, 5, 4),
        ((0.0, 1.0, 0.0), 2, 3, 7),
        ((0.0, 1.0, 0.0), 2, 7, 6),
        ((-1.0, 0.0, 0.0), 0, 4, 7),
        ((-1.0, 0.0, 0.0), 0, 7, 3),
        ((1.0, 0.0, 0.0), 1, 2, 6),
        ((1.0, 0.0, 0.0), 1, 6, 5),
    ]
    return [(n, v[a], v[b], v[c]) for (n, a, b, c) in faces]


def build_binary_stl_box(
    *,
    size: Tuple[float, float, float] = (20.0, 10.0, 10.0),
    offset: Tuple[float, float, float] = (0.0, 0.0, 0.0),
    header_text: str = "FormNote M4 E2E Binary STL",
) -> bytes:
    """Build a valid 12-triangle closed manifold binary STL (684 bytes)."""
    tris = _box_triangles(size, offset)
    header = header_text.encode("ascii", errors="ignore")[:80].ljust(80, b"\x00")
    chunks = [header, struct.pack("<I", len(tris))]
    for normal, v0, v1, v2 in tris:
        chunks.append(
            struct.pack(
                "<12fH",
                normal[0],
                normal[1],
                normal[2],
                v0[0],
                v0[1],
                v0[2],
                v1[0],
                v1[1],
                v1[2],
                v2[0],
                v2[1],
                v2[2],
                0,
            )
        )
    return b"".join(chunks)


def _make_cube_stl_bytes(
    *,
    origin: Tuple[float, float, float] = (0.0, 0.0, 0.0),
    size: float = 10.0,
    header_label: str = "FormNote M4 E2E Cube",
) -> bytes:
    s = float(size)
    ox, oy, oz = origin
    return build_binary_stl_box(
        size=(s, s, s),
        offset=(ox + s * 0.5, oy + s * 0.5, oz + s * 0.5),
        header_text=header_label,
    )


def build_ascii_stl_box(
    *,
    solid_name: str = "PlateAscii",
    size: Tuple[float, float, float] = (30.0, 15.0, 5.0),
    offset: Tuple[float, float, float] = (28.0, 0.0, 0.0),
) -> bytes:
    """Build a valid 12-triangle closed manifold ASCII STL."""
    tris = _box_triangles(size, offset)
    lines = [f"solid {solid_name}"]
    for normal, v0, v1, v2 in tris:
        lines.append(f"  facet normal {normal[0]:.6g} {normal[1]:.6g} {normal[2]:.6g}")
        lines.append("    outer loop")
        for vx, vy, vz in (v0, v1, v2):
            lines.append(f"      vertex {vx:.6g} {vy:.6g} {vz:.6g}")
        lines.append("    endloop")
        lines.append("  endfacet")
    lines.append(f"endsolid {solid_name}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def build_cad_review_v2(
    *,
    filename: str = "m4_e2e_assembly.stl",
    model_key: str = "e2e12345",
    part_ids: Sequence[str] = ("Jade", "Amber"),
) -> Dict[str, Any]:
    """Build a realistic cad-review/2 fixture covering annotations, boxes, measurements, and arrows."""
    p1 = [0.0, 0.0, 0.0]
    p2 = [10.0, 0.0, 0.0]
    return {
        "schema": "cad-review/2",
        "filename": filename,
        "modelKey": model_key,
        "units": "mm",
        "space": "assembled-before-review-translation",
        "parts": [
            {"partId": pid, "translation": [0.0, 0.0, 0.0], "visible": True}
            for pid in part_ids
        ],
        "annotations": [
            {
                "id": 1,
                "partId": part_ids[0],
                "xyz": [5.0, 2.0, 1.0],
                "note": "Check mounting boss fillet",
            }
        ],
        "boxes": [
            {
                "kind": "cut",
                "partId": part_ids[0],
                "center": [0.0, 0.0, 0.0],
                "size": [4.0, 4.0, 4.0],
            }
        ],
        "measurements": [
            {
                "points": [
                    {"partId": part_ids[0], "xyz": p1},
                    {"partId": part_ids[-1], "xyz": p2},
                ],
                "distance": math.dist(p1, p2),
                "targetDistance": 12.5,
            }
        ],
        "arrows": [
            {
                "id": 1,
                "partId": part_ids[0],
                "xyz": [1.0, 2.0, 3.0],
                "direction": [1.0, 0.0, 0.0],
                "distance": 3.5,
                "note": "Shift flange +X by 3.5 mm",
            }
        ],
    }


_make_review_payload = build_cad_review_v2


def _no_proxy_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def http_request(
    url: str,
    *,
    method: str = "GET",
    body: Optional[bytes] = None,
    headers: Optional[Mapping[str, str]] = None,
    timeout: float = 5.0,
) -> Tuple[int, Dict[str, str], bytes]:
    req = urllib.request.Request(
        url,
        data=body,
        method=method,
        headers=dict(headers or {}),
    )
    opener = _no_proxy_opener()
    try:
        with opener.open(req, timeout=timeout) as resp:
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return int(resp.status), hdrs, resp.read()
    except urllib.error.HTTPError as exc:
        hdrs = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
        try:
            data = exc.read()
        finally:
            exc.close()
        return int(exc.code), hdrs, data


_http_request = http_request


def raw_http_get(
    host: str,
    port: int,
    raw_target: str,
    timeout: float = 5.0,
) -> Tuple[int, Dict[str, str], bytes]:
    """Send an un-normalized HTTP GET request (preserving '..' and percent-encoding)."""
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.putrequest("GET", raw_target, skip_host=False, skip_accept_encoding=False)
        conn.endheaders()
        resp = conn.getresponse()
        hdrs = {k.lower(): v for k, v in resp.getheaders()}
        data = resp.read()
        return int(resp.status), hdrs, data
    finally:
        conn.close()


def _raw_http_request(host: str, port: int, request_line: str) -> Tuple[int, bytes]:
    """Send an exact HTTP/1.1 request line over TCP without URL normalization."""
    payload = (
        f"{request_line}\r\n"
        f"Host: {host}:{port}\r\n"
        f"Connection: close\r\n"
        f"\r\n"
    ).encode("ascii")
    with socket.create_connection((host, port), timeout=5.0) as sock:
        sock.sendall(payload)
        chunks: List[bytes] = []
        while True:
            buf = sock.recv(4096)
            if not buf:
                break
            chunks.append(buf)
    raw = b"".join(chunks)
    header_block, _, body = raw.partition(b"\r\n\r\n")
    first_line = header_block.split(b"\r\n", 1)[0].decode("ascii", errors="replace")
    parts = first_line.split(" ", 2)
    status = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 0
    return status, body


def terminate_pid(pid: int, port: Optional[int] = None, timeout: float = 4.0) -> None:
    """Cleanly terminate a spawned FormNote server process across platforms."""
    if pid <= 0:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                check=False,
            )
            return
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if port is not None and not is_port_open(port):
            return
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        except PermissionError:
            return
        time.sleep(0.05)

    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass


_terminate_pid = terminate_pid


def find_browser_binary() -> Optional[str]:
    env_chrome = os.environ.get("CHROME", "").strip()
    if env_chrome and Path(env_chrome).exists():
        return env_chrome
    for name in ("google-chrome", "chromium", "chromium-browser", "chrome"):
        found = shutil.which(name)
        if found:
            return found
    mac_chrome = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    if Path(mac_chrome).exists():
        return mac_chrome
    return None


CDP_PROBE_JS = r"""
'use strict';
const { spawn } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const cfg = JSON.parse(process.argv[1]);
const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'formnote-m4-e2e-chrome-'));
const chrome = spawn(
  cfg.chrome,
  [
    '--headless',
    '--no-sandbox',
    '--disable-dev-shm-usage',
    '--use-angle=swiftshader',
    '--enable-unsafe-swiftshader',
    '--remote-debugging-pipe',
    '--user-data-dir=' + profile,
    '--window-size=1280,900',
  ],
  { stdio: ['ignore', 'ignore', 'ignore', 'pipe', 'pipe'] }
);

let seq = 0;
let session;
let buffer = '';
let onLoad = null;
const pending = new Map();

chrome.stdio[4].setEncoding('utf8').on('data', chunk => {
  buffer += chunk;
  let end;
  while ((end = buffer.indexOf('\0')) >= 0) {
    const msg = JSON.parse(buffer.slice(0, end));
    buffer = buffer.slice(end + 1);
    if (msg.method === 'Page.loadEventFired' && onLoad) onLoad();
    if (msg.id) {
      const p = pending.get(msg.id);
      pending.delete(msg.id);
      if (msg.error) p.reject(new Error(msg.error.message));
      else p.resolve(msg.result);
    }
  }
});

function send(method, params = {}, sessionId = session) {
  return new Promise((resolve, reject) => {
    const id = ++seq;
    pending.set(id, { resolve, reject });
    chrome.stdio[3].write(JSON.stringify({ id, method, params, sessionId }) + '\0');
  });
}

async function navigate(url) {
  const loaded = new Promise(r => { onLoad = r; });
  await send('Page.navigate', { url });
  await loaded;
}

async function evaluate(expression) {
  const r = await send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true });
  if (r.exceptionDetails) {
    throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text);
  }
  return r.result.value;
}

const paint = () => evaluate('new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => r(true))))');

async function waitFor(fnExpr, timeoutMs = 4500) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    if (await evaluate(`Boolean((${fnExpr})())`)) return true;
    await new Promise(r => setTimeout(r, 50));
  }
  return false;
}

async function snapshot() {
  return evaluate(`(() => {
    const apiCalls = performance.getEntriesByType('resource')
      .map(e => e.name)
      .filter(n => n.includes('/api/'));
    const header = document.querySelector('header');
    const cv = document.getElementById('cv');
    let nonZeroAlpha = 0;
    if (cv && cv.width > 0 && cv.height > 0) {
      const d = cv.getContext('2d').getImageData(0, 0, cv.width, cv.height).data;
      for (let i = 3; i < d.length; i += 4) if (d[i] > 0) nonZeroAlpha++;
    }
    return {
      firstHeaderId: header && header.firstElementChild ? header.firstElementChild.id : null,
      logoPolygons: document.querySelectorAll('#brandLogo polygon').length,
      appVersion: document.getElementById('appVersion')?.textContent || '',
      partNames: Array.from(document.querySelectorAll('#parts .part span')).map(s => s.textContent),
      hud: document.getElementById('hud')?.textContent || '',
      status: document.getElementById('status')?.textContent || '',
      apiCalls,
      nonZeroAlpha,
    };
  })()`);
}

(async () => {
  try {
    const { targetId } = await send('Target.createTarget', { url: 'about:blank' }, undefined);
    session = (await send('Target.attachToTarget', { targetId, flatten: true }, undefined)).sessionId;
    await send('Page.enable');
    await send('Runtime.enable');

    // 1. Empty-param root URL -> must render ['Jade', 'Amber'] with 0 /api/ calls.
    await navigate(cfg.rootUrl);
    await paint();
    const emptySnap = await snapshot();

    let loadedTarget = false;
    let sessionSnap = null;
    let fallbackSnap = null;

    if (cfg.sessionUrl) {
      // 2. Valid ?session=<sid> URL -> must fetch /api/sessions/<sid> and load target STL models.
      await navigate(cfg.sessionUrl);
      loadedTarget = await waitFor(
        `() => {
          const names = Array.from(document.querySelectorAll('#parts .part span')).map(s => s.textContent);
          return names.length === 2 && !(names[0] === 'Jade' && names[1] === 'Amber');
        }`,
        4500
      );
      await paint();
      sessionSnap = await snapshot();
    }

    if (cfg.invalidSessionUrl) {
      // 3. Invalid ?session=<404> URL -> must safely fall back to ['Jade', 'Amber'].
      await navigate(cfg.invalidSessionUrl);
      await waitFor(
        `() => {
          const names = Array.from(document.querySelectorAll('#parts .part span')).map(s => s.textContent);
          return names.length === 2 && names[0] === 'Jade' && names[1] === 'Amber';
        }`,
        4500
      );
      await paint();
      fallbackSnap = await snapshot();
    }

    process.stdout.write(JSON.stringify({ emptySnap, loadedTarget, sessionSnap, fallbackSnap }));
  } finally {
    const exited = new Promise(resolve => chrome.once('exit', resolve));
    chrome.kill();
    await Promise.race([exited, new Promise(resolve => setTimeout(resolve, 1500))]);
    try { fs.rmSync(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 50 }); } catch {}
  }
})().catch(err => {
  process.stderr.write(String(err && err.stack ? err.stack : err) + '\n');
  process.exit(1);
});
"""


@dataclass
class StepResult:
    name: str
    status: str  # PASS | FAIL | SKIP
    detail: str


class M4E2ERunner:
    """Sequential 6-phase acceptance runner (with strict browser probe and --skip-browser)."""

    def __init__(self, *, skip_browser: bool = False) -> None:
        self.skip_browser = skip_browser
        self.results: List[StepResult] = []
        self.version = read_version(ROOT)

    def _record(self, name: str, status: str, detail: str) -> None:
        self.results.append(StepResult(name=name, status=status, detail=detail))
        print(f"[{status}] {name}: {detail}", flush=True)

    def _build_env(
        self,
        *,
        fake_home: Path,
        bin_dir: Path,
        skills_dir: Path,
        include_bin_in_path: bool = True,
        headless: bool = True,
    ) -> Dict[str, str]:
        env = os.environ.copy()
        env["HOME"] = str(fake_home)
        env["FORMNOTE_BIN_DIR"] = str(bin_dir)
        env["FORMNOTE_SKILLS_DIR"] = str(skills_dir)
        env.pop("PORT", None)
        if headless:
            env.pop("DISPLAY", None)
            env.pop("WAYLAND_DISPLAY", None)
        if include_bin_in_path:
            sep = os.pathsep
            existing = [p for p in env.get("PATH", "").split(sep) if p]
            env["PATH"] = sep.join([str(bin_dir), *existing])
        return env

    def _run_cli(
        self,
        cli_cmd: Sequence[str],
        args: Sequence[str],
        *,
        cwd: Path,
        env: Mapping[str, str],
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [*cli_cmd, *args],
            cwd=str(cwd),
            env=dict(env),
            capture_output=True,
            text=True,
            check=False,
        )

    def run_all(self) -> int:
        server_pid: Optional[int] = None
        port = find_free_loopback_port()

        with tempfile.TemporaryDirectory(prefix="formnote-m4-e2e-") as tmp_raw:
            tmp = Path(tmp_raw)
            fake_home = tmp / "home"
            bin_dir = tmp / "isolated_bin"
            skills_dir = tmp / "isolated_skills"
            unrelated_cwd = tmp / "unrelated_cwd"
            fixtures_dir = tmp / "fixtures"
            for d in (fake_home, unrelated_cwd, fixtures_dir):
                d.mkdir(parents=True, exist_ok=True)

            bin_stl_bytes = build_binary_stl_box()
            ascii_stl_bytes = build_ascii_stl_box()
            review_obj = build_cad_review_v2(filename="m4_e2e_assembly.stl", model_key="e2e12345")
            baseline_renamed_obj = build_cad_review_v2(
                filename="incoming/candidate_renamed_copy.stl",
                model_key="e2e12345",
            )
            baseline_mismatch_obj = build_cad_review_v2(
                filename="m4_e2e_assembly.stl",
                model_key="deadbeef",
            )

            bin_stl_path = fixtures_dir / "bracket_bin.stl"
            ascii_stl_path = fixtures_dir / "plate_ascii.stl"
            review_json_path = fixtures_dir / "review_v2.json"
            baseline_renamed_path = fixtures_dir / "baseline_renamed.json"
            baseline_mismatch_path = fixtures_dir / "baseline_mismatch.json"
            secret_txt_path = tmp / "secret_outside.txt"
            secret_marker = "FORMNOTE_HOST_SECRET_DO_NOT_LEAK"

            bin_stl_path.write_bytes(bin_stl_bytes)
            ascii_stl_path.write_bytes(ascii_stl_bytes)
            review_json_path.write_text(json.dumps(review_obj, indent=2), encoding="utf-8")
            baseline_renamed_path.write_text(
                json.dumps(baseline_renamed_obj, indent=2), encoding="utf-8"
            )
            baseline_mismatch_path.write_text(
                json.dumps(baseline_mismatch_obj, indent=2), encoding="utf-8"
            )
            secret_txt_path.write_text(secret_marker, encoding="utf-8")

            env = self._build_env(
                fake_home=fake_home,
                bin_dir=bin_dir,
                skills_dir=skills_dir,
                include_bin_in_path=True,
                headless=True,
            )

            use_posix_symlinks = os.name != "nt" and shutil.which("bash") is not None
            cli_cmd: List[str] = (
                [str(bin_dir / "formnote")]
                if use_posix_symlinks
                else [sys.executable, "-I", str(CLI_SCRIPT)]
            )

            try:
                if use_posix_symlinks:
                    self._phase_install_symlinks(bin_dir, skills_dir, env)
                else:
                    self._record(
                        "Phase 1 (install.sh symlinks)",
                        "SKIP",
                        "Non-POSIX environment without bash; falling back to direct formnote_cli.py",
                    )

                server_pid, sid1, sid2, url1 = self._phase_cli_view_single_instance(
                    cli_cmd=cli_cmd,
                    cwd=unrelated_cwd,
                    env=env,
                    port=port,
                    bin_stl=bin_stl_path,
                    ascii_stl=ascii_stl_path,
                    review_json=review_json_path,
                )

                self._phase_viewer_http_and_browser(
                    port=port,
                    sid1=sid1,
                    sid2=sid2,
                    session_url=url1,
                    bin_stl_bytes=bin_stl_bytes,
                    ascii_stl_bytes=ascii_stl_bytes,
                    review_json_bytes=review_json_path.read_bytes(),
                )

                self._phase_security_rejection(
                    port=port,
                    sid1=sid1,
                    secret_txt=secret_txt_path,
                    secret_marker=secret_marker,
                    fixtures_dir=fixtures_dir,
                )

                self._phase_cli_plan(
                    cli_cmd=cli_cmd,
                    cwd=unrelated_cwd,
                    env=env,
                    review_json=review_json_path,
                    baseline_renamed=baseline_renamed_path,
                    baseline_mismatch=baseline_mismatch_path,
                )

                self._phase_sha256_and_uninstall(
                    use_posix_symlinks=use_posix_symlinks,
                    bin_dir=bin_dir,
                    skills_dir=skills_dir,
                    env=env,
                )

            except AssertionError as exc:
                self._record("E2E Pipeline", "FAIL", str(exc))
            finally:
                if server_pid is not None:
                    terminate_pid(server_pid, port)

        failures = [r for r in self.results if r.status == "FAIL"]
        passes = [r for r in self.results if r.status == "PASS"]
        skips = [r for r in self.results if r.status == "SKIP"]
        print(
            f"\nM4 E2E Summary: {len(passes)} passed, {len(failures)} failed, {len(skips)} skipped.",
            flush=True,
        )
        return 1 if failures else 0

    def _phase_install_symlinks(
        self,
        bin_dir: Path,
        skills_dir: Path,
        env: Mapping[str, str],
    ) -> None:
        name = "Phase 1 (install.sh isolated symlink deploy & --check)"
        p1 = subprocess.run(
            ["bash", str(INSTALL_SH)],
            env=dict(env),
            capture_output=True,
            text=True,
            check=False,
        )
        if p1.returncode != 0:
            self._record(name, "FAIL", f"install.sh failed ({p1.returncode}): {p1.stderr.strip()}")
            raise AssertionError("install.sh failed")

        p2 = subprocess.run(
            ["bash", str(INSTALL_SH)],
            env=dict(env),
            capture_output=True,
            text=True,
            check=False,
        )
        if p2.returncode != 0:
            self._record(
                name, "FAIL", f"Idempotent install.sh failed ({p2.returncode}): {p2.stderr.strip()}"
            )
            raise AssertionError("Idempotent install.sh failed")

        cli_link = bin_dir / "formnote"
        skill_link = skills_dir / "formnote"
        if not cli_link.is_symlink() or cli_link.resolve() != BIN_FORMNOTE.resolve():
            self._record(name, "FAIL", f"CLI symlink mismatch: {cli_link} -> {cli_link.resolve()}")
            raise AssertionError("CLI symlink mismatch")
        if not skill_link.is_symlink() or skill_link.resolve() != SKILL_DIR.resolve():
            self._record(
                name, "FAIL", f"Skill symlink mismatch: {skill_link} -> {skill_link.resolve()}"
            )
            raise AssertionError("Skill symlink mismatch")

        chk = subprocess.run(
            ["bash", str(INSTALL_SH), "--check"],
            env=dict(env),
            capture_output=True,
            text=True,
            check=False,
        )
        if chk.returncode != 0:
            self._record(
                name, "FAIL", f"install.sh --check failed ({chk.returncode}): {chk.stderr.strip()}"
            )
            raise AssertionError("install.sh --check failed")

        skill_md_text = (skill_link / "SKILL.md").read_text(encoding="utf-8")
        if "formnote view" not in skill_md_text or "formnote plan" not in skill_md_text:
            self._record(
                name, "FAIL", "Linked SKILL.md missing formnote view / formnote plan guidance"
            )
            raise AssertionError("Linked SKILL.md incomplete")

        self._record(
            name,
            "PASS",
            f"Symlinks verified ({cli_link.name}, {skill_link.name}) and --check exited 0",
        )

    def _phase_cli_view_single_instance(
        self,
        *,
        cli_cmd: Sequence[str],
        cwd: Path,
        env: Mapping[str, str],
        port: int,
        bin_stl: Path,
        ascii_stl: Path,
        review_json: Path,
    ) -> Tuple[int, str, str, str]:
        name = "Phase 2 (symlinked formnote view auto-start & single-instance reuse)"

        st0 = self._run_cli(cli_cmd, ["status", "--port", str(port), "--json"], cwd=cwd, env=env)
        if st0.returncode == 0:
            self._record(
                name, "FAIL", f"Expected port {port} stopped before start, got: {st0.stdout}"
            )
            raise AssertionError("Port unexpectedly active")

        v1 = self._run_cli(
            cli_cmd,
            [
                "view",
                str(bin_stl),
                str(ascii_stl),
                "--port",
                str(port),
                "--no-open",
                "--title",
                "M4 E2E Multi-STL",
            ],
            cwd=cwd,
            env=env,
        )
        if v1.returncode != 0:
            self._record(
                name, "FAIL", f"formnote view #1 failed ({v1.returncode}): {v1.stderr.strip()}"
            )
            raise AssertionError("formnote view #1 failed")

        url1 = v1.stdout.strip().splitlines()[-1].strip()
        parsed1 = urllib.parse.urlsplit(url1)
        qs1 = urllib.parse.parse_qs(parsed1.query)
        sid1 = (qs1.get("session") or [""])[0]
        if (
            parsed1.scheme != "http"
            or parsed1.hostname != "127.0.0.1"
            or parsed1.port != port
            or not SID_RE.match(sid1)
        ):
            self._record(name, "FAIL", f"Malformed session URL #1: {url1!r}")
            raise AssertionError("Malformed session URL #1")

        st1 = self._run_cli(cli_cmd, ["status", "--port", str(port), "--json"], cwd=cwd, env=env)
        if st1.returncode != 0:
            self._record(
                name, "FAIL", f"formnote status #1 failed ({st1.returncode}): {st1.stderr.strip()}"
            )
            raise AssertionError("formnote status #1 failed")
        health1 = json.loads(st1.stdout)
        pid1 = int(health1["pid"])
        if health1.get("status") != "ok" or health1.get("service") != "formnote":
            self._record(name, "FAIL", f"Unexpected health payload: {health1}")
            raise AssertionError("Unexpected health payload")
        if health1.get("version") != self.version or health1.get("sessions") != 1:
            self._record(
                name,
                "FAIL",
                f"Unexpected version/sessions: {health1} (expected {self.version}, 1)",
            )
            raise AssertionError("Unexpected health metadata")

        v2 = self._run_cli(
            cli_cmd,
            [
                "view",
                str(bin_stl),
                str(review_json),
                "--port",
                str(port),
                "--no-open",
                "--title",
                "M4 E2E Review",
            ],
            cwd=cwd,
            env=env,
        )
        if v2.returncode != 0:
            self._record(
                name, "FAIL", f"formnote view #2 failed ({v2.returncode}): {v2.stderr.strip()}"
            )
            raise AssertionError("formnote view #2 failed")
        url2 = v2.stdout.strip().splitlines()[-1].strip()
        sid2 = (urllib.parse.parse_qs(urllib.parse.urlsplit(url2).query).get("session") or [""])[0]
        if not SID_RE.match(sid2) or sid2 == sid1:
            self._record(
                name, "FAIL", f"Expected distinct valid sid2, got sid1={sid1!r}, sid2={sid2!r}"
            )
            raise AssertionError("Invalid sid2")

        st2 = self._run_cli(cli_cmd, ["status", "--port", str(port), "--json"], cwd=cwd, env=env)
        if st2.returncode != 0:
            self._record(
                name, "FAIL", f"formnote status #2 failed ({st2.returncode}): {st2.stderr.strip()}"
            )
            raise AssertionError("formnote status #2 failed")
        health2 = json.loads(st2.stdout)
        if int(health2["pid"]) != pid1 or int(health2["sessions"]) != 2:
            self._record(
                name,
                "FAIL",
                f"Single-instance reuse failed: pid1={pid1}, health2={health2}",
            )
            raise AssertionError("Single-instance PID reuse failed")

        self._record(
            name,
            "PASS",
            f"Auto-started PID {pid1} on 127.0.0.1:{port} and reused same PID across 2 sessions",
        )
        return pid1, sid1, sid2, url1

    def _phase_viewer_http_and_browser(
        self,
        *,
        port: int,
        sid1: str,
        sid2: str,
        session_url: str,
        bin_stl_bytes: bytes,
        ascii_stl_bytes: bytes,
        review_json_bytes: bytes,
    ) -> None:
        base = f"http://127.0.0.1:{port}"

        http_name = "Phase 3a (Viewer HTTP & Session API byte-exact streaming)"
        status_root, hdr_root, body_root = http_request(f"{base}/")
        if status_root != 200 or "no-store" not in hdr_root.get("cache-control", ""):
            self._record(
                http_name, "FAIL", f"GET / failed: status={status_root}, headers={hdr_root}"
            )
            raise AssertionError("GET / failed")

        root_html = body_root.decode("utf-8")
        m_default = DEFAULT_DEMO_RE.search(root_html)
        if not m_default:
            self._record(http_name, "FAIL", "GET / HTML missing DEFAULT declaration")
            raise AssertionError("DEFAULT missing in served HTML")
        demo_ids = [item.get("id") for item in json.loads(m_default.group(1))]
        if demo_ids != EXPECTED_DEFAULT_DEMO:
            self._record(http_name, "FAIL", f"DEFAULT IDs mismatch: {demo_ids!r}")
            raise AssertionError("DEFAULT IDs mismatch")

        status_sess_page, hdr_sess_page, _ = http_request(session_url)
        if status_sess_page != 200 or "no-store" not in hdr_sess_page.get("cache-control", ""):
            self._record(http_name, "FAIL", f"GET {session_url} failed: status={status_sess_page}")
            raise AssertionError("GET /?session=<sid> failed")

        st_m1, hdr_m1, raw_m1 = http_request(f"{base}/api/sessions/{sid1}")
        if st_m1 != 200 or "no-store" not in hdr_m1.get("cache-control", ""):
            self._record(http_name, "FAIL", f"GET /api/sessions/{sid1} failed: {st_m1}")
            raise AssertionError("GET session 1 manifest failed")
        m1 = json.loads(raw_m1.decode("utf-8"))
        if len(m1.get("files", [])) != 2:
            self._record(http_name, "FAIL", f"Expected 2 files in sid1 manifest, got: {m1}")
            raise AssertionError("sid1 manifest file count mismatch")

        for idx, expected_bytes, expected_name, expected_kind in (
            (0, bin_stl_bytes, "bracket_bin.stl", "stl"),
            (1, ascii_stl_bytes, "plate_ascii.stl", "stl"),
        ):
            entry = m1["files"][idx]
            if entry.get("name") != expected_name or entry.get("kind") != expected_kind:
                self._record(http_name, "FAIL", f"Unexpected manifest entry[{idx}]: {entry}")
                raise AssertionError("Manifest entry mismatch")
            fst, fhdr, fbytes = http_request(f"{base}{entry['url']}")
            if fst != 200 or fbytes != expected_bytes:
                self._record(
                    http_name,
                    "FAIL",
                    f"File stream mismatch for {expected_name}: status={fst}, len={len(fbytes)} vs {len(expected_bytes)}",
                )
                raise AssertionError("STL stream mismatch")
            if (
                fhdr.get("x-content-type-options") != "nosniff"
                or "no-store" not in fhdr.get("cache-control", "")
            ):
                self._record(
                    http_name, "FAIL", f"Missing security/cache headers on {entry['url']}: {fhdr}"
                )
                raise AssertionError("Missing security headers on session file")

        st_m2, _, raw_m2 = http_request(f"{base}/api/sessions/{sid2}")
        if st_m2 != 200:
            self._record(http_name, "FAIL", f"GET /api/sessions/{sid2} failed: {st_m2}")
            raise AssertionError("GET session 2 manifest failed")
        m2 = json.loads(raw_m2.decode("utf-8"))
        fst_j, _, fbytes_j = http_request(f"{base}{m2['files'][1]['url']}")
        if fst_j != 200 or fbytes_j != review_json_bytes:
            self._record(http_name, "FAIL", f"cad-review/2 JSON stream mismatch: status={fst_j}")
            raise AssertionError("JSON stream mismatch")

        self._record(
            http_name,
            "PASS",
            "Verified /, /?session=<sid>, Binary STL (684B), ASCII STL, and cad-review/2 JSON streams",
        )

        browser_name = (
            "Phase 3b (Headless Browser ?session=<sid> auto-load & empty-param ['Jade','Amber'])"
        )
        if self.skip_browser:
            self._record(browser_name, "SKIP", "Skipped via --skip-browser flag")
            return

        chrome = find_browser_binary()
        node = shutil.which("node")
        if not chrome or not node:
            self._record(
                browser_name,
                "SKIP",
                f"Browser or Node unavailable (chrome={chrome!r}, node={node!r})",
            )
            return

        probe_cfg = {
            "chrome": chrome,
            "rootUrl": f"{base}/",
            "sessionUrl": session_url,
            "invalidSessionUrl": f"{base}/?session=nonexistent_e2e_sid_404",
        }
        proc = subprocess.run(
            [node, "-e", CDP_PROBE_JS, json.dumps(probe_cfg)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if proc.returncode != 0:
            self._record(
                browser_name, "FAIL", f"CDP probe failed ({proc.returncode}): {proc.stderr.strip()}"
            )
            raise AssertionError("Headless browser CDP probe failed")

        data = json.loads(proc.stdout)
        empty_snap = data["emptySnap"]
        session_snap = data["sessionSnap"]
        fallback_snap = data["fallbackSnap"]
        loaded_target = bool(data["loadedTarget"])

        errors: List[str] = []
        if empty_snap.get("partNames") != EXPECTED_DEFAULT_DEMO:
            errors.append(
                f"Empty-param '/' rendered {empty_snap.get('partNames')!r}, expected {EXPECTED_DEFAULT_DEMO!r}"
            )
        if empty_snap.get("apiCalls"):
            errors.append(
                f"Empty-param '/' made unexpected /api/ calls: {empty_snap.get('apiCalls')!r}"
            )
        if empty_snap.get("firstHeaderId") != "brandLogo" or empty_snap.get("logoPolygons") != 6:
            errors.append(f"Header brand logo invariant broken on '/': {empty_snap}")
        if empty_snap.get("appVersion") != self.version:
            errors.append(
                f"Header #appVersion mismatch on '/': {empty_snap.get('appVersion')!r} != {self.version!r}"
            )

        if not loaded_target:
            errors.append(
                f"Viewer at ?session={sid1} did NOT load target STL models "
                f"(partNames={session_snap.get('partNames')!r}, apiCalls={session_snap.get('apiCalls')!r})"
            )
        else:
            if not any(f"/api/sessions/{sid1}" in u for u in session_snap.get("apiCalls", [])):
                errors.append(f"Viewer at ?session={sid1} did not fetch /api/sessions/{sid1}")
            if session_snap.get("nonZeroAlpha", 0) <= 100:
                errors.append(
                    f"Viewer canvas appears blank after session load (nonZeroAlpha={session_snap.get('nonZeroAlpha')})"
                )
            if (
                session_snap.get("firstHeaderId") != "brandLogo"
                or session_snap.get("appVersion") != self.version
            ):
                errors.append(f"Header invariant broken on ?session={sid1}: {session_snap}")

        if fallback_snap.get("partNames") != EXPECTED_DEFAULT_DEMO:
            errors.append(
                f"Invalid ?session=404 did not fall back to ['Jade','Amber']: {fallback_snap.get('partNames')!r}"
            )

        if errors:
            self._record(browser_name, "FAIL", "; ".join(errors))
            return

        self._record(
            browser_name,
            "PASS",
            f"Empty-param rendered {empty_snap['partNames']} (0 /api/ calls); "
            f"?session={sid1} loaded {session_snap['partNames']} ({session_snap['nonZeroAlpha']} px); "
            f"invalid session fell back to {fallback_snap['partNames']}",
        )

    def _phase_security_rejection(
        self,
        *,
        port: int,
        sid1: str,
        secret_txt: Path,
        secret_marker: str,
        fixtures_dir: Path,
    ) -> None:
        name = "Phase 4 (Unauthorized host path & traversal 403/404 rejection)"
        base = f"http://127.0.0.1:{port}"
        marker_bytes = secret_marker.encode("utf-8")

        traversal_paths = [
            f"/../{secret_txt.name}",
            f"/%2e%2e/{secret_txt.name}",
            "/..%2f..%2fetc/passwd",
            "/vendor/../../VERSION",
            f"/\\..\\{secret_txt.name}",
            f"/{secret_txt.name}",
            "/api/sessions/nonexistent_e2e_sid_404",
            f"/api/sessions/{sid1}/files/99",
            f"/api/sessions/{sid1}/files/..%2f0",
        ]
        for raw_target in traversal_paths:
            code, _, body = raw_http_get("127.0.0.1", port, raw_target)
            allowed_codes = (400, 403, 404) if raw_target.startswith("/api/") else (403, 404)
            if code not in allowed_codes:
                self._record(
                    name, "FAIL", f"Expected {allowed_codes} for {raw_target!r}, got HTTP {code}"
                )
                raise AssertionError(f"Unexpected status {code} for {raw_target}")
            if marker_bytes in body:
                self._record(name, "FAIL", f"Host secret leaked via {raw_target!r}!")
                raise AssertionError("Host secret leaked")

        payload_txt = json.dumps({"files": [str(secret_txt)]}).encode("utf-8")
        c_txt, _, b_txt = http_request(
            f"{base}/api/sessions",
            method="POST",
            body=payload_txt,
            headers={"Content-Type": "application/json"},
        )
        if c_txt != 400 or marker_bytes in b_txt:
            self._record(name, "FAIL", f"Expected 400 for .txt registration, got HTTP {c_txt}")
            raise AssertionError("Unwhitelisted .txt registration not rejected")

        payload_dir = json.dumps({"files": [str(fixtures_dir)]}).encode("utf-8")
        c_dir, _, _ = http_request(
            f"{base}/api/sessions",
            method="POST",
            body=payload_dir,
            headers={"Content-Type": "application/json"},
        )
        if c_dir != 400:
            self._record(
                name, "FAIL", f"Expected 400 for directory registration, got HTTP {c_dir}"
            )
            raise AssertionError("Directory registration not rejected")

        payload_missing = json.dumps(
            {"files": [str(fixtures_dir / "does_not_exist.stl")]}
        ).encode("utf-8")
        c_miss, _, _ = http_request(
            f"{base}/api/sessions",
            method="POST",
            body=payload_missing,
            headers={"Content-Type": "application/json"},
        )
        if c_miss != 404:
            self._record(
                name, "FAIL", f"Expected 404 for missing .stl registration, got HTTP {c_miss}"
            )
            raise AssertionError("Missing file registration not rejected")

        self._record(
            name,
            "PASS",
            f"All {len(traversal_paths)} traversal/OOB requests + 3 invalid session registrations rejected cleanly",
        )

    def _phase_cli_plan(
        self,
        *,
        cli_cmd: Sequence[str],
        cwd: Path,
        env: Mapping[str, str],
        review_json: Path,
        baseline_renamed: Path,
        baseline_mismatch: Path,
    ) -> None:
        name = "Phase 5 (symlinked formnote plan revision plan & --baseline)"

        p_direct = self._run_cli(cli_cmd, ["plan", "--", str(review_json)], cwd=cwd, env=env)
        if p_direct.returncode != 0:
            self._record(
                name,
                "FAIL",
                f"formnote plan failed ({p_direct.returncode}): {p_direct.stderr.strip()}",
            )
            raise AssertionError("formnote plan failed")
        plan_out = json.loads(p_direct.stdout)
        if plan_out.get("schema") != "formnote-plan/1":
            self._record(name, "FAIL", f"Unexpected plan schema: {plan_out.get('schema')!r}")
            raise AssertionError("Unexpected plan schema")

        proposals = plan_out.get("proposals", [])
        kinds = {p.get("kind") for p in proposals}
        required_kinds = {"propose_directional_move", "verify_distance"}
        if not required_kinds.issubset(kinds):
            self._record(
                name,
                "FAIL",
                f"Missing expected proposal kinds {required_kinds - kinds}; got {kinds}",
            )
            raise AssertionError("Missing expected proposals")

        dist_prop = next(p for p in proposals if p.get("kind") == "verify_distance")
        if (
            abs(dist_prop.get("targetDistance", 0) - 12.5) > 1e-6
            or abs(dist_prop.get("deltaToTarget", 0) - 2.5) > 1e-6
        ):
            self._record(name, "FAIL", f"Unexpected targetDistance/deltaToTarget: {dist_prop}")
            raise AssertionError("verify_distance delta mismatch")

        move_prop = next(p for p in proposals if p.get("kind") == "propose_directional_move")
        if move_prop.get("direction") != [1.0, 0.0, 0.0] or abs(
            move_prop.get("distance", 0) - 3.5
        ) > 1e-6:
            self._record(name, "FAIL", f"Unexpected directional move proposal: {move_prop}")
            raise AssertionError("propose_directional_move mismatch")

        p_base = self._run_cli(
            cli_cmd,
            ["plan", "--baseline", str(baseline_renamed), "--", str(review_json)],
            cwd=cwd,
            env=env,
        )
        if p_base.returncode != 0:
            self._record(
                name,
                "FAIL",
                f"formnote plan --baseline (renamed) failed ({p_base.returncode}): {p_base.stderr}",
            )
            raise AssertionError("formnote plan --baseline renamed failed")
        base_out = json.loads(p_base.stdout)
        if "filename_differs" not in str(base_out.get("baseline", "")) or not base_out.get(
            "warnings"
        ):
            self._record(
                name, "FAIL", f"Expected filename_differs warning in baseline output: {base_out}"
            )
            raise AssertionError("Baseline filename notice missing")

        p_bad = self._run_cli(
            cli_cmd,
            ["plan", "--baseline", str(baseline_mismatch), "--", str(review_json)],
            cwd=cwd,
            env=env,
        )
        if p_bad.returncode != 2 or "modelKey" not in p_bad.stderr:
            self._record(
                name,
                "FAIL",
                f"Expected exit 2 + modelKey error, got rc={p_bad.returncode}, stderr={p_bad.stderr!r}",
            )
            raise AssertionError("Mismatched baseline not rejected")

        self._record(
            name,
            "PASS",
            f"Verified formnote-plan/1 ({len(proposals)} proposals), renamed --baseline notice, and modelKey mismatch block",
        )

    def _phase_sha256_and_uninstall(
        self,
        *,
        use_posix_symlinks: bool,
        bin_dir: Path,
        skills_dir: Path,
        env: Mapping[str, str],
    ) -> None:
        sha_name = "Phase 6a (Dual-end static asset SHA-256 consistency)"
        mismatches: List[str] = []
        digests: List[str] = []
        for src_rel, dst_rel in SYNC_PAIRS:
            src = ROOT / src_rel
            dst = ROOT / dst_rel
            if not src.is_file() or not dst.is_file():
                mismatches.append(f"Missing {src_rel} or {dst_rel}")
                continue
            h_src = sha256_file(src)
            h_dst = sha256_file(dst)
            if h_src != h_dst:
                mismatches.append(f"{src_rel} ({h_src[:12]}) != {dst_rel} ({h_dst[:12]})")
            else:
                digests.append(f"{Path(src_rel).name}:{h_src[:10]}")
        if mismatches:
            self._record(sha_name, "FAIL", "; ".join(mismatches))
            raise AssertionError("Dual-end SHA-256 mismatch")
        self._record(
            sha_name, "PASS", f"All {len(SYNC_PAIRS)} pairs identical ({', '.join(digests)})"
        )

        un_name = "Phase 6b (install.sh --uninstall clean removal)"
        if not use_posix_symlinks:
            self._record(un_name, "SKIP", "Non-POSIX environment without bash")
            return

        unrelated_file = bin_dir / "keep_me.txt"
        unrelated_file.write_text("do not delete", encoding="utf-8")

        un = subprocess.run(
            ["bash", str(INSTALL_SH), "--uninstall"],
            env=dict(env),
            capture_output=True,
            text=True,
            check=False,
        )
        if un.returncode != 0:
            self._record(
                un_name,
                "FAIL",
                f"install.sh --uninstall failed ({un.returncode}): {un.stderr.strip()}",
            )
            raise AssertionError("install.sh --uninstall failed")
        if (bin_dir / "formnote").exists() or (bin_dir / "formnote").is_symlink():
            self._record(un_name, "FAIL", "CLI symlink still present after --uninstall")
            raise AssertionError("CLI symlink not removed")
        if (skills_dir / "formnote").exists() or (skills_dir / "formnote").is_symlink():
            self._record(un_name, "FAIL", "Skill symlink still present after --uninstall")
            raise AssertionError("Skill symlink not removed")
        if not unrelated_file.is_file():
            self._record(un_name, "FAIL", "Unrelated file was deleted by --uninstall")
            raise AssertionError("Unrelated file deleted")

        chk_after = subprocess.run(
            ["bash", str(INSTALL_SH), "--check"],
            env=dict(env),
            capture_output=True,
            text=True,
            check=False,
        )
        if chk_after.returncode == 0:
            self._record(
                un_name, "FAIL", "install.sh --check unexpectedly passed after --uninstall"
            )
            raise AssertionError("--check passed after --uninstall")

        self._record(
            un_name,
            "PASS",
            "Removed both symlinks cleanly, preserved unrelated files, --check failed as expected",
        )


class M4EndToEndVerificationTest(unittest.TestCase):
    """Comprehensive unittest end-to-end verification of FormNote M4 contracts."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="formnote-m4-e2e-")
        self.tmp_dir = Path(self._tmp.name)
        self.fake_home = self.tmp_dir / "home"
        self.bin_dir = self.tmp_dir / "bin"
        self.skills_dir = self.tmp_dir / "skills"
        self.work_dir = self.tmp_dir / "workspace"
        self.fake_home.mkdir(parents=True, exist_ok=True)
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self._spawned_pids: List[Tuple[int, Optional[int]]] = []
        self._spawned_procs: List[subprocess.Popen[bytes]] = []
        self.expected_version = read_version(REPO_ROOT)
        self.use_posix_symlinks = os.name != "nt" and shutil.which("bash") is not None

    def tearDown(self) -> None:
        for proc in self._spawned_procs:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2.0)
        for pid, port in self._spawned_pids:
            terminate_pid(pid, port)
        self._tmp.cleanup()

    def _sandbox_env(self, *, include_bin_in_path: bool = True) -> Dict[str, str]:
        env = os.environ.copy()
        env["HOME"] = str(self.fake_home)
        env["FORMNOTE_BIN_DIR"] = str(self.bin_dir)
        env["FORMNOTE_SKILLS_DIR"] = str(self.skills_dir)
        env.pop("DISPLAY", None)
        env.pop("WAYLAND_DISPLAY", None)
        env.pop("PORT", None)
        sep = os.pathsep
        base_path = env.get("PATH", "/usr/bin:/bin")
        parts = [p for p in base_path.split(sep) if p and p != str(self.bin_dir)]
        if include_bin_in_path:
            env["PATH"] = sep.join([str(self.bin_dir), *parts])
        else:
            env["PATH"] = sep.join(parts)
        return env

    def _run_install(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(INSTALL_SH), *args],
            cwd=str(self.work_dir),
            env=self._sandbox_env(include_bin_in_path=True),
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )

    def _run_installed_formnote(
        self,
        *args: str,
        cwd: Optional[Path] = None,
        extra_env: Optional[Dict[str, str]] = None,
    ) -> subprocess.CompletedProcess[str]:
        env = self._sandbox_env(include_bin_in_path=True)
        if extra_env:
            env.update(extra_env)
        cmd = (
            [str(self.bin_dir / "formnote"), *args]
            if self.use_posix_symlinks
            else [sys.executable, "-I", str(CLI_PY), *args]
        )
        return subprocess.run(
            cmd,
            cwd=str(cwd or self.work_dir),
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )

    def _install_sandbox_symlinks(self) -> None:
        if not self.use_posix_symlinks:
            return
        res = self._run_install()
        self.assertEqual(res.returncode, 0, f"install.sh failed: {res.stderr}")

    def test_01_isolated_install_check_cli_and_uninstall_lifecycle(self) -> None:
        """Verify install.sh idempotent symlink creation, --check, SKILL.md guidance, and --uninstall."""
        if not self.use_posix_symlinks:
            self.skipTest("install.sh symlink verification requires POSIX bash")

        cli_dst = self.bin_dir / "formnote"
        skill_dst = self.skills_dir / "formnote"

        r1 = self._run_install()
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertTrue(cli_dst.is_symlink())
        self.assertTrue(skill_dst.is_symlink())
        self.assertEqual(cli_dst.resolve(), BIN_FORMNOTE.resolve())
        self.assertEqual(skill_dst.resolve(), SKILL_DIR.resolve())

        # Idempotent re-install
        r2 = self._run_install()
        self.assertEqual(r2.returncode, 0, r2.stderr)

        # --check succeeds
        chk = self._run_install("--check")
        self.assertEqual(chk.returncode, 0, chk.stderr)

        # Installed skill symlink exposes SKILL.md with formnote view & formnote plan guidance
        installed_skill_md = skill_dst / "SKILL.md"
        self.assertTrue(installed_skill_md.is_file())
        skill_text = installed_skill_md.read_text(encoding="utf-8")
        self.assertIn("formnote view", skill_text)
        self.assertIn("formnote plan", skill_text)

        # Symlinked CLI runs from an unrelated working directory
        ver = self._run_installed_formnote("--version")
        self.assertEqual(ver.returncode, 0, ver.stderr)
        self.assertEqual(ver.stdout.strip(), self.expected_version)

        # Unrelated file in bin_dir must survive --uninstall
        unrelated_file = self.bin_dir / "keep_me.txt"
        unrelated_file.write_text("do not delete", encoding="utf-8")

        un = self._run_install("--uninstall")
        self.assertEqual(un.returncode, 0, un.stderr)
        self.assertFalse(cli_dst.exists() or cli_dst.is_symlink())
        self.assertFalse(skill_dst.exists() or skill_dst.is_symlink())
        self.assertTrue(unrelated_file.is_file())

        chk_after = self._run_install("--check")
        self.assertNotEqual(chk_after.returncode, 0)

    def test_02_single_instance_view_autostart_reuse_and_file_streaming(self) -> None:
        """Verify formnote view cold-starts server.py, reuses single PID, and streams Binary/ASCII STL & JSON."""
        self._install_sandbox_symlinks()
        port = find_free_loopback_port()

        part_bin = self.work_dir / "bracket_bin.stl"
        part_ascii = self.work_dir / "plate_ascii.stl"
        review_json = self.work_dir / "review.json"
        bin_stl_bytes = build_binary_stl_box()
        ascii_stl_bytes = build_ascii_stl_box()
        review_bytes = json.dumps(build_cad_review_v2(), ensure_ascii=True).encode("utf-8")
        part_bin.write_bytes(bin_stl_bytes)
        part_ascii.write_bytes(ascii_stl_bytes)
        review_json.write_bytes(review_bytes)

        # Before startup: formnote status must report stopped (non-zero)
        st_before = self._run_installed_formnote("status", "--port", str(port), "--json")
        self.assertEqual(st_before.returncode, 1)
        st_before_obj = json.loads(st_before.stdout)
        self.assertEqual(st_before_obj["status"], "stopped")

        # 1st view call: cold-starts single-instance daemon and registers Binary + ASCII STL
        v1 = self._run_installed_formnote(
            "view", "--port", str(port), "--no-open", str(part_bin), str(part_ascii)
        )
        self.assertEqual(v1.returncode, 0, f"view 1 failed: {v1.stderr}")
        url1 = v1.stdout.strip().splitlines()[-1].strip()
        parsed1 = urllib.parse.urlparse(url1)
        self.assertEqual(parsed1.scheme, "http")
        self.assertEqual(parsed1.hostname, "127.0.0.1")
        self.assertEqual(parsed1.port, port)
        sid1 = urllib.parse.parse_qs(parsed1.query).get("session", [""])[0]
        self.assertRegex(sid1, SID_RE)

        st1 = self._run_installed_formnote("status", "--port", str(port), "--json")
        self.assertEqual(st1.returncode, 0, st1.stderr)
        health1 = json.loads(st1.stdout)
        self.assertEqual(health1["status"], "ok")
        self.assertEqual(health1["service"], "formnote")
        self.assertEqual(health1["version"], self.expected_version)
        self.assertEqual(health1["port"], port)
        self.assertGreaterEqual(health1["sessions"], 1)
        pid1 = int(health1["pid"])
        self.assertGreater(pid1, 0)
        self._spawned_pids.append((pid1, port))

        # Verify GET /api/health headers
        code, hdrs, body = http_request(f"http://127.0.0.1:{port}/api/health")
        self.assertEqual(code, 200)
        self.assertEqual(hdrs.get("cache-control"), "no-store")
        self.assertIn("application/json", hdrs.get("content-type", ""))
        self.assertEqual(json.loads(body.decode("utf-8"))["pid"], pid1)

        # Verify GET /api/sessions/<sid1> metadata & zero host-path leakage
        code, hdrs, body = http_request(f"http://127.0.0.1:{port}/api/sessions/{sid1}")
        self.assertEqual(code, 200)
        self.assertEqual(hdrs.get("cache-control"), "no-store")
        body_text = body.decode("utf-8")
        self.assertNotIn(str(self.work_dir), body_text)
        self.assertNotIn(str(self.tmp_dir), body_text)
        sess1 = json.loads(body_text)
        self.assertEqual(sess1["sid"], sid1)
        self.assertEqual(
            [(f["name"], f["kind"], f["size"]) for f in sess1["files"]],
            [
                ("bracket_bin.stl", "stl", len(bin_stl_bytes)),
                ("plate_ascii.stl", "stl", len(ascii_stl_bytes)),
            ],
        )

        # Verify controlled file streaming byte-for-byte (Binary + ASCII STL)
        for idx, expected_bytes in enumerate((bin_stl_bytes, ascii_stl_bytes)):
            fcode, fhdrs, raw_file = http_request(
                f"http://127.0.0.1:{port}/api/sessions/{sid1}/files/{idx}"
            )
            self.assertEqual(fcode, 200)
            self.assertEqual(fhdrs.get("cache-control"), "no-store")
            self.assertEqual(fhdrs.get("x-content-type-options"), "nosniff")
            self.assertEqual(raw_file, expected_bytes)

        # 2nd view call: reuses running single-instance PID and registers multi-file session
        v2 = self._run_installed_formnote(
            "view",
            "--port",
            str(port),
            "--no-open",
            "--title",
            "M4 Multi-File Assembly",
            str(part_bin),
            str(part_ascii),
            str(review_json),
        )
        self.assertEqual(v2.returncode, 0, f"view 2 failed: {v2.stderr}")
        url2 = v2.stdout.strip().splitlines()[-1].strip()
        sid2 = urllib.parse.parse_qs(urllib.parse.urlparse(url2).query).get("session", [""])[0]
        self.assertRegex(sid2, SID_RE)
        self.assertNotEqual(sid2, sid1)

        st2 = self._run_installed_formnote("status", "--port", str(port), "--json")
        self.assertEqual(st2.returncode, 0, st2.stderr)
        health2 = json.loads(st2.stdout)
        self.assertEqual(
            int(health2["pid"]), pid1, "Second formnote view must reuse single-instance PID"
        )
        self.assertGreaterEqual(health2["sessions"], 2)

        # Verify all 3 files in session 2
        code, _, body2 = http_request(f"http://127.0.0.1:{port}/api/sessions/{sid2}")
        self.assertEqual(code, 200)
        sess2 = json.loads(body2.decode("utf-8"))
        self.assertEqual(sess2["title"], "M4 Multi-File Assembly")
        self.assertEqual(
            [(f["name"], f["kind"]) for f in sess2["files"]],
            [
                ("bracket_bin.stl", "stl"),
                ("plate_ascii.stl", "stl"),
                ("review.json", "json"),
            ],
        )
        for idx, expected_bytes in enumerate((bin_stl_bytes, ascii_stl_bytes, review_bytes)):
            fcode, fhdrs, fdata = http_request(
                f"http://127.0.0.1:{port}/api/sessions/{sid2}/files/{idx}"
            )
            self.assertEqual(fcode, 200)
            self.assertEqual(fhdrs.get("cache-control"), "no-store")
            self.assertEqual(fdata, expected_bytes)

        # Verify static viewer assets served with Cache-Control: no-store & DEFAULT ['Jade','Amber']
        code, hdrs, index_body = http_request(f"http://127.0.0.1:{port}/")
        self.assertEqual(code, 200)
        self.assertEqual(hdrs.get("cache-control"), "no-store")
        self.assertEqual(index_body, INDEX_HTML.read_bytes())
        m_default = DEFAULT_DEMO_RE.search(index_body.decode("utf-8"))
        self.assertIsNotNone(m_default)
        assert m_default is not None
        self.assertEqual(
            [item.get("id") for item in json.loads(m_default.group(1))],
            EXPECTED_DEFAULT_DEMO,
        )

        # Verify /?session=<sid1> serves viewer with Cache-Control: no-store
        code, hdrs, _ = http_request(url1)
        self.assertEqual(code, 200)
        self.assertEqual(hdrs.get("cache-control"), "no-store")

        code, hdrs, _ = http_request(f"http://127.0.0.1:{port}/vendor/solid-tools.js")
        self.assertEqual(code, 200)
        self.assertEqual(hdrs.get("cache-control"), "no-store")

        # Shut down daemon and verify status returns stopped
        terminate_pid(pid1, port)
        st_after = self._run_installed_formnote("status", "--port", str(port), "--json")
        self.assertEqual(st_after.returncode, 1)

    def test_03_security_boundaries_loopback_whitelist_and_traversal(self) -> None:
        """Verify loopback-only guard, whitelist enforcement, and path traversal rejection."""
        self._install_sandbox_symlinks()
        port = find_free_loopback_port()

        proc = subprocess.Popen(
            [
                sys.executable,
                "-I",
                str(SERVER_PY),
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--quiet",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self._spawned_procs.append(proc)

        deadline = time.monotonic() + 5.0
        ready = False
        while time.monotonic() < deadline:
            try:
                code, _, _ = http_request(f"http://127.0.0.1:{port}/api/health", timeout=0.5)
                if code == 200:
                    ready = True
                    break
            except OSError:
                time.sleep(0.05)
        self.assertTrue(ready, "server.py did not become healthy within timeout")

        good_stl = self.work_dir / "valid.stl"
        good_stl.write_bytes(build_binary_stl_box())
        secret_marker = "FORMNOTE_HOST_SECRET_DO_NOT_LEAK"
        bad_txt = self.work_dir / "secret.txt"
        bad_txt.write_text(secret_marker, encoding="utf-8")
        sub_dir = self.work_dir / "subdir"
        sub_dir.mkdir()
        missing_stl = self.work_dir / "does_not_exist.stl"

        # 1. Non-whitelist extension rejected by API (400) and CLI (non-zero)
        code, _, body = http_request(
            f"http://127.0.0.1:{port}/api/sessions",
            method="POST",
            body=json.dumps({"files": [str(bad_txt)]}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(code, 400)
        self.assertNotIn(secret_marker.encode("utf-8"), body)

        cli_bad = self._run_installed_formnote(
            "view", "--port", str(port), "--no-open", str(bad_txt)
        )
        self.assertNotEqual(cli_bad.returncode, 0)

        # 2. Directory rejected (400) & missing file rejected (404)
        code, _, _ = http_request(
            f"http://127.0.0.1:{port}/api/sessions",
            method="POST",
            body=json.dumps({"files": [str(sub_dir)]}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(code, 400)

        code, _, _ = http_request(
            f"http://127.0.0.1:{port}/api/sessions",
            method="POST",
            body=json.dumps({"files": [str(missing_stl)]}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(code, 404)

        # 3. Register one valid session, then probe traversal and out-of-range indices
        code, _, body = http_request(
            f"http://127.0.0.1:{port}/api/sessions",
            method="POST",
            body=json.dumps({"files": [str(good_stl)]}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(code, 201)
        sid = json.loads(body.decode("utf-8"))["sid"]

        code, _, _ = http_request(f"http://127.0.0.1:{port}/api/sessions/nonexistent_sid_xyz")
        self.assertEqual(code, 404)

        code, _, _ = http_request(f"http://127.0.0.1:{port}/api/sessions/{sid}/files/99")
        self.assertEqual(code, 404)

        # Raw TCP path traversal probes must never return 200 or leak secret
        for req_line in (
            "GET /api/sessions/../../etc/passwd HTTP/1.1",
            f"GET /api/sessions/{sid}/files/../../etc/passwd HTTP/1.1",
            f"GET /api/sessions/{sid}/files/..%2F..%2Fetc%2Fpasswd HTTP/1.1",
            "GET /../../etc/passwd HTTP/1.1",
            f"GET /../{bad_txt.name} HTTP/1.1",
            f"GET /%2e%2e/{bad_txt.name} HTTP/1.1",
            "GET /vendor/../../VERSION HTTP/1.1",
            f"GET /\\..\\{bad_txt.name} HTTP/1.1",
        ):
            status, raw_body = _raw_http_request("127.0.0.1", port, req_line)
            self.assertIn(status, (400, 403, 404), f"Unexpected status {status} for {req_line}")
            self.assertNotIn(secret_marker.encode("utf-8"), raw_body)

        # 4. Loopback address predicate check
        server_mod = _load_server_module()
        for allowed in ("127.0.0.1", "127.0.0.2", "::1", "::ffff:127.0.0.1"):
            self.assertTrue(
                server_mod.is_loopback_address(allowed),
                f"Expected loopback allowed: {allowed}",
            )
        for denied in ("192.168.1.10", "10.0.0.1", "8.8.8.8", "2001:db8::1", "0.0.0.0", ""):
            self.assertFalse(
                server_mod.is_loopback_address(denied),
                f"Expected non-loopback denied: {denied}",
            )

    def test_04_lossless_plan_forwarding_and_baseline_contract(self) -> None:
        """Verify formnote plan losslessly forwards args, stdout, stderr, and exit codes."""
        self._install_sandbox_symlinks()

        review_path = self.work_dir / "review.json"
        baseline_renamed = self.work_dir / "candidate_copy.json"
        baseline_mismatch = self.work_dir / "wrong_model.json"

        review_path.write_text(
            json.dumps(build_cad_review_v2(filename="orig/part_v1.stl", model_key="1234abcd")),
            encoding="utf-8",
        )
        baseline_renamed.write_text(
            json.dumps(
                build_cad_review_v2(filename="incoming/part_copy.stl", model_key="1234abcd")
            ),
            encoding="utf-8",
        )
        baseline_mismatch.write_text(
            json.dumps(build_cad_review_v2(filename="orig/part_v1.stl", model_key="deadbeef")),
            encoding="utf-8",
        )

        # --help exits 0
        help_res = self._run_installed_formnote("plan", "--help")
        self.assertEqual(help_res.returncode, 0, help_res.stderr)
        self.assertIn("--baseline", help_res.stdout)

        # Direct plan.py vs formnote plan produce byte-identical JSON
        direct = subprocess.run(
            [sys.executable, "-I", str(PLAN_PY), str(review_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        via_cli = self._run_installed_formnote("plan", str(review_path))
        self.assertEqual(direct.returncode, 0, direct.stderr)
        self.assertEqual(via_cli.returncode, 0, via_cli.stderr)
        self.assertEqual(via_cli.stdout, direct.stdout)

        plan_obj = json.loads(via_cli.stdout)
        self.assertEqual(plan_obj["schema"], "formnote-plan/1")
        kinds = [p.get("kind") for p in plan_obj.get("proposals", [])]
        self.assertIn("propose_directional_move", kinds)
        self.assertIn("verify_distance", kinds)
        dist_props = [p for p in plan_obj["proposals"] if p.get("kind") == "verify_distance"]
        self.assertAlmostEqual(dist_props[0].get("targetDistance", 0.0), 12.5, places=6)
        self.assertAlmostEqual(dist_props[0].get("deltaToTarget", 0.0), 2.5, places=6)

        move_props = [
            p for p in plan_obj["proposals"] if p.get("kind") == "propose_directional_move"
        ]
        self.assertEqual(move_props[0].get("direction"), [1.0, 0.0, 0.0])
        self.assertAlmostEqual(move_props[0].get("distance", 0.0), 3.5, places=6)

        # --baseline with filename difference succeeds with canonical warning
        renamed_res = self._run_installed_formnote(
            "plan", "--baseline", str(baseline_renamed), "--", str(review_path)
        )
        self.assertEqual(renamed_res.returncode, 0, renamed_res.stderr)
        renamed_obj = json.loads(renamed_res.stdout)
        self.assertEqual(
            renamed_obj["baseline"],
            "viewer_identity_matches_filename_differs_not_proof_of_provenance",
        )
        self.assertEqual(renamed_obj["baselineFilename"], "incoming/part_copy.stl")
        self.assertTrue(renamed_obj.get("warnings"))
        self.assertIn(
            "Note: Candidate baseline filename differs from review filename",
            renamed_res.stderr,
        )

        # --baseline with modelKey mismatch exits with status 2
        mismatch_res = self._run_installed_formnote(
            "plan", "--baseline", str(baseline_mismatch), "--", str(review_path)
        )
        self.assertEqual(mismatch_res.returncode, 2)
        self.assertEqual(mismatch_res.stdout, "")
        self.assertIn("modelKey", mismatch_res.stderr)

    def test_05_ssot_offline_contracts_and_sha256_consistency(self) -> None:
        """Verify SSOT build sync, dual-end SHA-256 consistency, repo contracts, and UI badge invariants."""
        build_res = subprocess.run(
            [sys.executable, "-I", str(BUILD_VIEWER_PY)],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(build_res.returncode, 0, f"build_viewer.py failed: {build_res.stderr}")

        contract_res = subprocess.run(
            [sys.executable, "-I", str(REPO_CONTRACTS_PY)],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            contract_res.returncode,
            0,
            f"verify_repo_contracts.py failed:\n{contract_res.stdout}\n{contract_res.stderr}",
        )

        # Dual-end static asset SHA-256 byte-for-byte consistency across all 4 pairs
        for src_rel, dst_rel in SYNC_PAIRS:
            src = REPO_ROOT / src_rel
            dst = REPO_ROOT / dst_rel
            self.assertTrue(src.is_file(), f"Missing {src_rel}")
            self.assertTrue(dst.is_file(), f"Missing {dst_rel}")
            self.assertEqual(
                sha256_file(src),
                sha256_file(dst),
                f"SHA-256 mismatch between {src_rel} and {dst_rel}",
            )

        # Both root and skill viewer HTML retain #brandLogo and VERSION-synced #appVersion
        for html_path in (INDEX_HTML, SKILL_INDEX_HTML):
            html = html_path.read_text(encoding="utf-8")
            self.assertIn('id="brandLogo"', html, f"Missing #brandLogo in {html_path}")
            ver_match = APP_VERSION_RE.search(html)
            self.assertIsNotNone(ver_match, f"Missing #appVersion in {html_path}")
            assert ver_match is not None
            self.assertEqual(ver_match.group(1).strip(), self.expected_version)

        # If Seam 6 browser session auto-load test is present and node is available, run it end-to-end
        if SESSION_VIEWER_TEST_CJS.is_file() and shutil.which("node"):
            node_res = subprocess.run(
                ["node", "--test", str(SESSION_VIEWER_TEST_CJS)],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            self.assertEqual(
                node_res.returncode,
                0,
                f"session-viewer-autoload.test.cjs failed:\n{node_res.stdout}\n{node_res.stderr}",
            )

    def test_06_headless_browser_empty_param_and_session_probe(self) -> None:
        """Verify headless Chromium renders ['Jade','Amber'] on '/' and checks ?session=<sid> when Seam 6 is present."""
        if os.environ.get("FORMNOTE_E2E_SKIP_BROWSER", "").strip() in ("1", "true", "yes"):
            self.skipTest("Browser probe skipped via FORMNOTE_E2E_SKIP_BROWSER")

        chrome = find_browser_binary()
        node = shutil.which("node")
        if not chrome or not node:
            self.skipTest(f"Chrome or Node unavailable (chrome={chrome!r}, node={node!r})")

        self._install_sandbox_symlinks()
        port = find_free_loopback_port()

        part_bin = self.work_dir / "bracket_bin.stl"
        part_ascii = self.work_dir / "plate_ascii.stl"
        part_bin.write_bytes(build_binary_stl_box())
        part_ascii.write_bytes(build_ascii_stl_box())

        v1 = self._run_installed_formnote(
            "view", "--port", str(port), "--no-open", str(part_bin), str(part_ascii)
        )
        self.assertEqual(v1.returncode, 0, f"view failed: {v1.stderr}")
        session_url = v1.stdout.strip().splitlines()[-1].strip()
        sid = urllib.parse.parse_qs(urllib.parse.urlparse(session_url).query).get("session", [""])[0]

        st1 = self._run_installed_formnote("status", "--port", str(port), "--json")
        self.assertEqual(st1.returncode, 0, st1.stderr)
        pid = int(json.loads(st1.stdout)["pid"])
        self._spawned_pids.append((pid, port))

        base = f"http://127.0.0.1:{port}"
        has_seam6 = SESSION_VIEWER_TEST_CJS.is_file()
        probe_cfg: Dict[str, Any] = {
            "chrome": chrome,
            "rootUrl": f"{base}/",
            "sessionUrl": session_url if has_seam6 else "",
            "invalidSessionUrl": f"{base}/?session=nonexistent_e2e_sid_404" if has_seam6 else "",
        }
        proc = subprocess.run(
            [node, "-e", CDP_PROBE_JS, json.dumps(probe_cfg)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"CDP probe failed: {proc.stderr}")

        data = json.loads(proc.stdout)
        empty_snap = data["emptySnap"]
        self.assertEqual(empty_snap.get("partNames"), EXPECTED_DEFAULT_DEMO)
        self.assertEqual(empty_snap.get("apiCalls"), [])
        self.assertEqual(empty_snap.get("firstHeaderId"), "brandLogo")
        self.assertEqual(empty_snap.get("logoPolygons"), 6)
        self.assertEqual(empty_snap.get("appVersion"), self.expected_version)

        if has_seam6:
            self.assertTrue(data["loadedTarget"], f"?session={sid} did not auto-load target STL")
            session_snap = data["sessionSnap"]
            self.assertTrue(
                any(f"/api/sessions/{sid}" in u for u in session_snap.get("apiCalls", []))
            )
            self.assertGreater(session_snap.get("nonZeroAlpha", 0), 100)
            self.assertEqual(session_snap.get("firstHeaderId"), "brandLogo")
            self.assertEqual(session_snap.get("appVersion"), self.expected_version)
            self.assertEqual(data["fallbackSnap"].get("partNames"), EXPECTED_DEFAULT_DEMO)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run FormNote M4 full-chain end-to-end acceptance verification.",
        add_help=True,
    )
    parser.add_argument(
        "--runner",
        action="store_true",
        help="Run the sequential 6-phase M4E2ERunner CLI instead of unittest.",
    )
    parser.add_argument(
        "--skip-browser",
        action="store_true",
        help="Skip headless Chromium CDP checks (HTTP/API & CLI checks still run).",
    )
    args, remaining = parser.parse_known_args(argv)
    if args.runner or args.skip_browser:
        runner = M4E2ERunner(skip_browser=args.skip_browser)
        return runner.run_all()

    suite = unittest.defaultTestLoader.loadTestsFromTestCase(M4EndToEndVerificationTest)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
