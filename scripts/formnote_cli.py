#!/usr/bin/env python3
"""Global CLI controller for FormNote (view / plan / serve / status).

Pure Python 3 standard library; compatible with ``python3 -I`` (isolated mode)
and zero external dependencies.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
SERVER_SCRIPT = REPO_ROOT / "server.py"
PLAN_SCRIPT = REPO_ROOT / "skill" / "formnote" / "scripts" / "plan.py"
VERSION_FILE = REPO_ROOT / "VERSION"

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 18765
SERVICE_NAME = "formnote"
CONTROL_HEADER_NAME = "X-FormNote-Control"
CONTROL_SHUTDOWN_VALUE = "shutdown"

MAX_STL_BYTES = 128 * 1024 * 1024  # 128 MiB
MAX_JSON_BYTES = 8 * 1024 * 1024  # 8 MiB
ALLOWED_EXT_LIMITS: Mapping[str, int] = {
    ".stl": MAX_STL_BYTES,
    ".json": MAX_JSON_BYTES,
}
ALLOWED_EXTENSIONS = ALLOWED_EXT_LIMITS

HEALTH_TIMEOUT_SECONDS = 1.5
STARTUP_TIMEOUT_SECONDS = 5.0
SHUTDOWN_TIMEOUT_SECONDS = 5.0
STARTUP_POLL_INTERVAL = 0.05


def read_version(repo_root: Optional[Path] = None) -> str:
    version_path = VERSION_FILE if repo_root is None else Path(repo_root) / "VERSION"
    try:
        text = version_path.read_text(encoding="utf-8").strip()
        if text:
            return text
    except OSError:
        pass
    return "v0.0.0"


def _parse_port(raw: str, source: str) -> int:
    try:
        port = int(str(raw).strip())
    except ValueError as exc:
        raise ValueError(f"Invalid port from {source}: {raw!r}") from exc
    if not (1 <= port <= 65535):
        raise ValueError(f"Port from {source} out of range (1-65535): {port}")
    return port


def resolve_port(
    cli_port: Optional[int] = None,
    env: Optional[Mapping[str, str]] = None,
) -> int:
    """Resolve target port with precedence: --port > PORT env > DEFAULT_PORT."""
    if cli_port is not None:
        return _parse_port(str(cli_port), "--port")
    env_map = os.environ if env is None else env
    env_port = env_map.get("PORT")
    if env_port is not None and env_port.strip() != "":
        return _parse_port(env_port, "PORT")
    return DEFAULT_PORT


def is_loopback_host(host: str) -> bool:
    cleaned = host.strip()
    if cleaned.lower() == "localhost":
        return True
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1]
    if "%" in cleaned:
        cleaned = cleaned.split("%", 1)[0]
    try:
        addr = ipaddress.ip_address(cleaned)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        return addr.ipv4_mapped.is_loopback
    return addr.is_loopback


def format_url_host(host: str) -> str:
    """Format host for HTTP URLs (bracket IPv6 literals; map 0.0.0.0/:: to loopback)."""
    cleaned = host.strip()
    if cleaned in ("0.0.0.0", ""):
        return "127.0.0.1"
    if cleaned == "::":
        return "[::1]"
    if ":" in cleaned and not (cleaned.startswith("[") and cleaned.endswith("]")):
        return f"[{cleaned}]"
    return cleaned


format_host_for_url = format_url_host


def base_url(host: str, port: int) -> str:
    return f"http://{format_url_host(host)}:{port}"


def _no_proxy_opener() -> urllib.request.OpenerDirector:
    """Build an opener that bypasses system HTTP proxies for local loopback calls."""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def probe_health(
    host: str,
    port: int,
    timeout: float = HEALTH_TIMEOUT_SECONDS,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Query GET /api/health on the target host/port."""
    url = f"{base_url(host, port)}/api/health"
    req = urllib.request.Request(url, method="GET")
    opener = _no_proxy_opener()
    try:
        with opener.open(req, timeout=timeout) as resp:
            if resp.status != 200:
                return None, f"Unexpected HTTP status {resp.status}"
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        try:
            exc.close()
        except Exception:  # noqa: BLE001
            pass
        return None, f"HTTP {exc.code}: {exc.reason}"
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        return None, str(exc)

    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        return None, f"Invalid health JSON: {exc}"

    if (
        not isinstance(data, dict)
        or data.get("status") != "ok"
        or data.get("service") != SERVICE_NAME
    ):
        return None, "Target endpoint is not a healthy FormNote server."

    return data, None


def request_server_shutdown(
    host: str,
    port: int,
    timeout: float = 2.0,
) -> Tuple[bool, Optional[int], Optional[str]]:
    """Request graceful loopback shutdown via POST /api/shutdown."""
    url = f"{base_url(host, port)}/api/shutdown"
    req = urllib.request.Request(
        url,
        data=b"",
        method="POST",
        headers={
            "Content-Length": "0",
            CONTROL_HEADER_NAME: CONTROL_SHUTDOWN_VALUE,
        },
    )
    opener = _no_proxy_opener()
    try:
        with opener.open(req, timeout=timeout) as resp:
            resp.read()
            return (resp.status == 200), resp.status, None
    except urllib.error.HTTPError as exc:
        code = exc.code
        reason = exc.reason
        try:
            exc.close()
        except Exception:  # noqa: BLE001
            pass
        return False, code, f"HTTP {code}: {reason}"
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        return False, None, str(exc)


def stop_server(
    host: str,
    port: int,
    *,
    timeout: float = SHUTDOWN_TIMEOUT_SECONDS,
    poll_interval: float = STARTUP_POLL_INTERVAL,
) -> Tuple[bool, Optional[Dict[str, Any]]]:
    """Stop a running FormNote server on host:port. Returns (was_running, prior_health)."""
    health, _ = probe_health(host, port, timeout=0.8)
    if health is None:
        return False, None

    ok, status_code, err = request_server_shutdown(host, port, timeout=2.0)
    if not ok:
        pid = health.get("pid")
        # Fallback for pre-v1.3.0 FormNote daemons that do not expose /api/shutdown.
        if (
            status_code in (404, 405)
            and isinstance(pid, int)
            and pid > 0
            and pid != os.getpid()
        ):
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                return True, health
            except OSError as kill_exc:
                raise RuntimeError(
                    f"Failed to stop legacy FormNote server (pid={pid}): {kill_exc}"
                ) from kill_exc
        else:
            # Server may have already closed right as we requested shutdown; verify below.
            still_up, _ = probe_health(host, port, timeout=0.4)
            if still_up is not None:
                raise RuntimeError(
                    f"Failed to stop FormNote server on {host}:{port} ({err})."
                )
            return True, health

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        still_up, _ = probe_health(host, port, timeout=0.3)
        if still_up is None:
            return True, health
        time.sleep(poll_interval)

    raise RuntimeError(
        f"Timed out waiting for FormNote server on {host}:{port} to stop."
    )


def start_daemon_server(
    host: str,
    port: int,
    *,
    server_script: Optional[Path] = None,
) -> subprocess.Popen[bytes]:
    """Start server.py detached in the background."""
    script_path = SERVER_SCRIPT if server_script is None else Path(server_script)
    cmd = [
        sys.executable,
        "-I",
        str(script_path),
        "--host",
        host,
        "--port",
        str(port),
        "--quiet",
    ]
    return subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
    )


def ensure_server_running(
    host: str,
    port: int,
    *,
    startup_timeout: float = STARTUP_TIMEOUT_SECONDS,
    poll_interval: float = STARTUP_POLL_INTERVAL,
    expected_version: Optional[str] = None,
    server_script: Optional[Path] = None,
) -> Dict[str, Any]:
    """Reuse an already-running FormNote server, auto-restarting on version mismatch."""
    local_version = read_version() if expected_version is None else expected_version
    health, _ = probe_health(host, port, timeout=0.8)
    if health is not None:
        running_version = str(health.get("version") or "")
        if not local_version or running_version == local_version:
            return health
        print(
            f"FormNote server version mismatch (running {running_version or 'unknown'}, "
            f"local {local_version}); restarting...",
            file=sys.stderr,
            flush=True,
        )
        stop_server(host, port, timeout=SHUTDOWN_TIMEOUT_SECONDS, poll_interval=poll_interval)

    proc = start_daemon_server(host, port, server_script=server_script)

    deadline = time.monotonic() + startup_timeout
    last_err = "timed out waiting for server health check"
    while time.monotonic() < deadline:
        health, err = probe_health(host, port, timeout=0.5)
        if health is not None:
            return health
        if err:
            last_err = err
        exit_code = proc.poll()
        if exit_code is not None:
            raise RuntimeError(
                f"FormNote server failed to start on {host}:{port} (exit code {exit_code})."
            )
        time.sleep(poll_interval)

    if proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=1.5)
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass

    raise RuntimeError(
        f"Timed out waiting for FormNote server on {host}:{port} ({last_err})."
    )


def validate_local_files(raw_files: Sequence[str]) -> List[str]:
    """Validate and resolve local whitelist files (.stl / .json) before registration."""
    if not raw_files:
        raise ValueError("At least one .stl or .json file is required.")

    resolved: List[str] = []
    for raw in raw_files:
        if not raw or "\x00" in raw:
            raise ValueError(f"Invalid file path: {raw!r}")
        real = os.path.realpath(raw)
        try:
            st = os.stat(real)
        except FileNotFoundError as exc:
            raise ValueError(f"File not found: {raw}") from exc
        except PermissionError as exc:
            raise ValueError(f"File is not readable: {raw}") from exc
        except OSError as exc:
            raise ValueError(f"Cannot access file {raw}: {exc}") from exc

        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"Path is not a regular file: {raw}")

        ext = os.path.splitext(real)[1].lower()
        max_bytes = ALLOWED_EXT_LIMITS.get(ext)
        if max_bytes is None:
            raise ValueError(
                f"Unsupported file type for {raw!r}; allowed extensions: .stl, .json"
            )
        if st.st_size > max_bytes:
            raise ValueError(
                f"File {raw!r} exceeds size limit ({st.st_size} > {max_bytes} bytes)."
            )

        try:
            with open(real, "rb"):
                pass
        except OSError as exc:
            raise ValueError(f"Unable to read file {raw}: {exc}") from exc

        resolved.append(real)
    return resolved


def register_session(
    host: str,
    port: int,
    files: Sequence[str],
    *,
    title: str = "",
    timeout: float = 5.0,
) -> Dict[str, Any]:
    """Register a whitelist file session via POST /api/sessions."""
    url = f"{base_url(host, port)}/api/sessions"
    payload = json.dumps(
        {"files": list(files), "title": title},
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={"Content-Type": "application/json; charset=utf-8"},
    )
    opener = _no_proxy_opener()
    try:
        with opener.open(req, timeout=timeout) as resp:
            body = resp.read()
    except urllib.error.HTTPError as exc:
        detail = f"HTTP {exc.code}"
        try:
            err_raw = exc.read().decode("utf-8", errors="replace")
            err_obj = json.loads(err_raw)
            if isinstance(err_obj, dict) and err_obj.get("message"):
                detail = f"HTTP {exc.code}: {err_obj['message']}"
        except Exception:  # noqa: BLE001
            pass
        finally:
            exc.close()
        raise RuntimeError(f"Failed to register session ({detail}).") from exc
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise RuntimeError(f"Failed to connect to FormNote server: {exc}") from exc

    try:
        manifest = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise RuntimeError(f"Invalid session response JSON: {exc}") from exc
    if not isinstance(manifest, dict) or not manifest.get("sid"):
        raise RuntimeError("Server returned malformed session manifest.")
    return manifest


def has_graphical_environment(env: Optional[Mapping[str, str]] = None) -> bool:
    """Detect whether a desktop GUI session is available for launching a browser."""
    env_map = os.environ if env is None else env
    if sys.platform.startswith("linux"):
        return bool(
            (env_map.get("DISPLAY") or "").strip()
            or (env_map.get("WAYLAND_DISPLAY") or "").strip()
        )
    if sys.platform in ("darwin", "win32"):
        return True
    return False


def open_url_in_browser(
    url: str,
    env: Optional[Mapping[str, str]] = None,
) -> bool:
    """Attempt to open URL in a new browser tab without blocking. Returns True if launched."""
    if not has_graphical_environment(env):
        return False

    env_map = dict(os.environ if env is None else env)
    try:
        if sys.platform.startswith("linux"):
            xdg_open = shutil.which("xdg-open", path=env_map.get("PATH"))
            if xdg_open:
                subprocess.Popen(
                    [xdg_open, url],
                    env=env_map,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                    close_fds=True,
                )
                return True
            gio = shutil.which("gio", path=env_map.get("PATH"))
            if gio:
                subprocess.Popen(
                    [gio, "open", url],
                    env=env_map,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                    close_fds=True,
                )
                return True
            return False

        if sys.platform == "darwin":
            opener = shutil.which("open", path=env_map.get("PATH"))
            if not opener:
                return False
            subprocess.Popen(
                [opener, url],
                env=env_map,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                close_fds=True,
            )
            return True

        if sys.platform == "win32":
            startfile = getattr(os, "startfile", None)
            if callable(startfile):
                startfile(url)
                return True
            return False
    except OSError:
        return False

    return False


def cmd_view(argv: Sequence[str], env: Optional[Mapping[str, str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="formnote view",
        description="Open local STL/JSON files in the FormNote single-instance viewer.",
    )
    parser.add_argument(
        "files",
        nargs="+",
        help="One or more local .stl or .json files to inspect.",
    )
    parser.add_argument(
        "--host",
        default=DEFAULT_HOST,
        help=f"Loopback server host (default: {DEFAULT_HOST}).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help=f"Server port (overrides PORT env; default: {DEFAULT_PORT}).",
    )
    parser.add_argument(
        "--no-open",
        action="store_true",
        help="Print the session URL without launching a browser.",
    )
    parser.add_argument(
        "--title",
        default="",
        help="Optional session title shown in viewer.",
    )
    args = parser.parse_args(argv)

    try:
        port = resolve_port(cli_port=args.port, env=env)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    if not is_loopback_host(args.host):
        print(
            f"Error: --host must be a loopback address (got {args.host!r}).",
            file=sys.stderr,
        )
        return 2

    try:
        resolved_files = validate_local_files(args.files)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    try:
        ensure_server_running(args.host, port)
        manifest = register_session(
            args.host,
            port,
            resolved_files,
            title=args.title,
        )
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    url_path = manifest.get("urlPath") or f"/?session={manifest['sid']}"
    session_url = f"{base_url(args.host, port)}{url_path}"

    if not args.no_open:
        open_url_in_browser(session_url, env=env)

    print(session_url, flush=True)
    return 0


def cmd_plan(argv: Sequence[str]) -> int:
    """Losslessly forward all arguments, stdio, and exit code to plan.py."""
    proc = subprocess.run(
        [sys.executable, "-I", str(PLAN_SCRIPT), *argv],
        check=False,
    )
    return int(proc.returncode)


def cmd_serve(argv: Sequence[str]) -> int:
    """Run server.py in the foreground."""
    parser = argparse.ArgumentParser(
        prog="formnote serve",
        description="Run the FormNote local session gateway in the foreground.",
    )
    parser.add_argument(
        "--host",
        default=DEFAULT_HOST,
        help=f"Bind address (default: {DEFAULT_HOST}).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help=f"Listen port (overrides PORT env; default: {DEFAULT_PORT}).",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress per-request access logs.",
    )
    args = parser.parse_args(argv)

    server_argv: List[str] = ["--host", args.host]
    if args.port is not None:
        server_argv.extend(["--port", str(args.port)])
    if args.quiet:
        server_argv.append("--quiet")

    try:
        proc = subprocess.run(
            [sys.executable, "-I", str(SERVER_SCRIPT), *server_argv],
            check=False,
        )
        return int(proc.returncode)
    except KeyboardInterrupt:
        return 0


def cmd_status(argv: Sequence[str], env: Optional[Mapping[str, str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="formnote status",
        description="Check whether the FormNote single-instance server is running.",
    )
    parser.add_argument(
        "--host",
        default=DEFAULT_HOST,
        help=f"Server host (default: {DEFAULT_HOST}).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help=f"Server port (overrides PORT env; default: {DEFAULT_PORT}).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Output machine-readable single-line JSON.",
    )
    args = parser.parse_args(argv)

    try:
        port = resolve_port(cli_port=args.port, env=env)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    health, err = probe_health(args.host, port, timeout=1.0)
    if health is not None:
        if args.as_json:
            print(json.dumps(health, ensure_ascii=True, allow_nan=False), flush=True)
        else:
            print(
                f"FormNote running at {base_url(str(health.get('host', args.host)), int(health.get('port', port)))}/ "
                f"(version={health.get('version')}, pid={health.get('pid')}, "
                f"sessions={health.get('sessions')})",
                flush=True,
            )
        return 0

    if args.as_json:
        stopped = {
            "status": "stopped",
            "service": SERVICE_NAME,
            "host": args.host,
            "port": port,
            "error": err or "unreachable",
        }
        print(json.dumps(stopped, ensure_ascii=True, allow_nan=False), flush=True)
    else:
        print(
            f"FormNote is not running on {args.host}:{port} ({err or 'unreachable'}).",
            file=sys.stderr,
        )
    return 1


def cmd_stop(argv: Sequence[str], env: Optional[Mapping[str, str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="formnote stop",
        description="Stop the running FormNote single-instance local session gateway.",
    )
    parser.add_argument(
        "--host",
        default=DEFAULT_HOST,
        help=f"Server host (default: {DEFAULT_HOST}).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help=f"Server port (overrides PORT env; default: {DEFAULT_PORT}).",
    )
    args = parser.parse_args(argv)

    try:
        port = resolve_port(cli_port=args.port, env=env)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    if not is_loopback_host(args.host):
        print(
            f"Error: --host must be a loopback address (got {args.host!r}).",
            file=sys.stderr,
        )
        return 2

    try:
        was_running, prior = stop_server(args.host, port)
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if not was_running:
        print(f"FormNote is not running on {args.host}:{port}.", flush=True)
        return 0

    pid = prior.get("pid") if isinstance(prior, dict) else None
    version = prior.get("version") if isinstance(prior, dict) else None
    print(
        f"Stopped FormNote server on {args.host}:{port} "
        f"(version={version}, pid={pid}).",
        flush=True,
    )
    return 0


def cmd_restart(argv: Sequence[str], env: Optional[Mapping[str, str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="formnote restart",
        description="Restart the FormNote single-instance local session gateway.",
    )
    parser.add_argument(
        "--host",
        default=DEFAULT_HOST,
        help=f"Server host (default: {DEFAULT_HOST}).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help=f"Server port (overrides PORT env; default: {DEFAULT_PORT}).",
    )
    args = parser.parse_args(argv)

    try:
        port = resolve_port(cli_port=args.port, env=env)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    if not is_loopback_host(args.host):
        print(
            f"Error: --host must be a loopback address (got {args.host!r}).",
            file=sys.stderr,
        )
        return 2

    try:
        stop_server(args.host, port)
        health = ensure_server_running(args.host, port)
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(
        f"FormNote running at {base_url(str(health.get('host', args.host)), int(health.get('port', port)))}/ "
        f"(version={health.get('version')}, pid={health.get('pid')})",
        flush=True,
    )
    return 0


def _run_git(repo_root: Path, *git_args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo_root), *git_args],
        capture_output=True,
        text=True,
        check=False,
    )


def cmd_update(
    argv: Sequence[str],
    env: Optional[Mapping[str, str]] = None,
    *,
    repo_root: Optional[Path] = None,
) -> int:
    parser = argparse.ArgumentParser(
        prog="formnote update",
        description=(
            "Explicitly check for or apply fast-forward Git updates for this "
            "FormNote installation, restarting the running local gateway if needed."
        ),
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Check whether upstream updates are available without modifying the working tree.",
    )
    parser.add_argument(
        "--host",
        default=DEFAULT_HOST,
        help=f"Loopback server host for automatic restart (default: {DEFAULT_HOST}).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help=f"Server port for automatic restart (overrides PORT env; default: {DEFAULT_PORT}).",
    )
    parser.add_argument(
        "--no-restart",
        action="store_true",
        help="Do not automatically restart a running FormNote server after updating.",
    )
    args = parser.parse_args(argv)

    try:
        port = resolve_port(cli_port=args.port, env=env)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    if not is_loopback_host(args.host):
        print(
            f"Error: --host must be a loopback address (got {args.host!r}).",
            file=sys.stderr,
        )
        return 2

    target_root = REPO_ROOT if repo_root is None else Path(repo_root).resolve()

    if shutil.which("git") is None:
        print("Error: git executable not found in PATH.", file=sys.stderr)
        return 1

    inside = _run_git(target_root, "rev-parse", "--is-inside-work-tree")
    if inside.returncode != 0 or inside.stdout.strip().lower() != "true":
        print(
            f"Error: FormNote installation is not a Git repository ({target_root}).",
            file=sys.stderr,
        )
        return 2

    dirty_proc = _run_git(target_root, "status", "--porcelain")
    if dirty_proc.returncode != 0:
        print(f"Error: failed to inspect Git status: {dirty_proc.stderr.strip()}", file=sys.stderr)
        return 1
    is_dirty = bool(dirty_proc.stdout.strip())
    if is_dirty and not args.check:
        print(
            "Error: local uncommitted changes detected in the FormNote repository; "
            "commit or stash them before running 'formnote update'.",
            file=sys.stderr,
        )
        return 2

    upstream_proc = _run_git(
        target_root,
        "rev-parse",
        "--abbrev-ref",
        "--symbolic-full-name",
        "@{u}",
    )
    if upstream_proc.returncode != 0 or not upstream_proc.stdout.strip():
        print(
            "Error: current branch has no configured upstream tracking branch.",
            file=sys.stderr,
        )
        return 1
    upstream = upstream_proc.stdout.strip()

    fetch_proc = _run_git(target_root, "fetch", "--quiet")
    if fetch_proc.returncode != 0:
        detail = fetch_proc.stderr.strip() or f"exit code {fetch_proc.returncode}"
        print(f"Error: git fetch failed ({detail}).", file=sys.stderr)
        return 1

    counts_proc = _run_git(
        target_root,
        "rev-list",
        "--left-right",
        "--count",
        f"HEAD...{upstream}",
    )
    if counts_proc.returncode != 0:
        print(
            f"Error: failed to compare HEAD with {upstream}: {counts_proc.stderr.strip()}",
            file=sys.stderr,
        )
        return 1

    parts = counts_proc.stdout.strip().split()
    if len(parts) != 2:
        print(f"Error: unexpected git rev-list output: {counts_proc.stdout!r}", file=sys.stderr)
        return 1
    ahead, behind = int(parts[0]), int(parts[1])

    old_version = read_version(target_root)
    old_head = _run_git(target_root, "rev-parse", "--short", "HEAD").stdout.strip()

    if args.check:
        dirty_note = " (working tree has local modifications)" if is_dirty else ""
        if behind == 0 and ahead == 0:
            print(
                f"FormNote {old_version} ({old_head}) is up to date with {upstream}.{dirty_note}",
                flush=True,
            )
        elif behind > 0 and ahead == 0:
            print(
                f"Update available: {behind} commit(s) behind {upstream} "
                f"(current: {old_version} {old_head}).{dirty_note}",
                flush=True,
            )
        elif ahead > 0 and behind == 0:
            print(
                f"FormNote {old_version} ({old_head}) is {ahead} commit(s) ahead of {upstream}.{dirty_note}",
                flush=True,
            )
        else:
            print(
                f"FormNote {old_version} ({old_head}) has diverged from {upstream} "
                f"({ahead} ahead, {behind} behind).{dirty_note}",
                flush=True,
            )
        return 0

    if ahead > 0 and behind > 0:
        print(
            f"Error: local branch has diverged from {upstream} "
            f"({ahead} ahead, {behind} behind); refusing non-fast-forward update.",
            file=sys.stderr,
        )
        return 2

    updated = False
    new_version = old_version
    new_head = old_head
    if behind > 0:
        pull_proc = _run_git(target_root, "pull", "--ff-only")
        if pull_proc.returncode != 0:
            detail = pull_proc.stderr.strip() or pull_proc.stdout.strip()
            print(f"Error: git pull --ff-only failed ({detail}).", file=sys.stderr)
            return 1
        updated = True
        new_version = read_version(target_root)
        new_head = _run_git(target_root, "rev-parse", "--short", "HEAD").stdout.strip()
        print(
            f"Updated FormNote: {old_version} ({old_head}) -> {new_version} ({new_head}).",
            flush=True,
        )
    else:
        print(f"FormNote {old_version} ({old_head}) is already up to date.", flush=True)

    if not args.no_restart:
        health, _ = probe_health(args.host, port, timeout=0.8)
        if health is not None and (updated or str(health.get("version") or "") != new_version):
            try:
                stop_server(args.host, port)
                restarted = ensure_server_running(
                    args.host,
                    port,
                    expected_version=new_version,
                    server_script=target_root / "server.py",
                )
            except RuntimeError as exc:
                print(f"Warning: updated files, but failed to restart server: {exc}", file=sys.stderr)
                return 1
            print(
                f"Restarted FormNote server at "
                f"{base_url(str(restarted.get('host', args.host)), int(restarted.get('port', port)))}/ "
                f"(version={restarted.get('version')}, pid={restarted.get('pid')}).",
                flush=True,
            )

    return 0


def _print_root_help() -> None:
    print(
        f"FormNote CLI ({read_version()})\n"
        "\n"
        "Usage:\n"
        "  formnote view <files...> [--host 127.0.0.1] [--port 18765] [--no-open] [--title TITLE]\n"
        "  formnote plan [args...]\n"
        "  formnote serve [--host 127.0.0.1] [--port 18765] [--quiet]\n"
        "  formnote status [--host 127.0.0.1] [--port 18765] [--json]\n"
        "  formnote stop [--host 127.0.0.1] [--port 18765]\n"
        "  formnote restart [--host 127.0.0.1] [--port 18765]\n"
        "  formnote update [--check] [--host 127.0.0.1] [--port 18765] [--no-restart]\n"
        "  formnote --version | --help\n",
        end="",
        flush=True,
    )


def main(
    argv: Optional[Sequence[str]] = None,
    env: Optional[Mapping[str, str]] = None,
) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if not raw_argv or raw_argv[0] in ("-h", "--help"):
        _print_root_help()
        return 0
    if raw_argv[0] in ("-V", "--version"):
        print(read_version(), flush=True)
        return 0

    subcmd = raw_argv[0]
    rest = raw_argv[1:]

    if subcmd == "view":
        return cmd_view(rest, env=env)
    if subcmd == "plan":
        return cmd_plan(rest)
    if subcmd == "serve":
        return cmd_serve(rest)
    if subcmd == "status":
        return cmd_status(rest, env=env)
    if subcmd == "stop":
        return cmd_stop(rest, env=env)
    if subcmd == "restart":
        return cmd_restart(rest, env=env)
    if subcmd == "update":
        return cmd_update(rest, env=env)

    print(f"Error: unknown subcommand {subcmd!r}. Run 'formnote --help' for usage.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
