#!/usr/bin/env python3
"""Repository contract verifier for FormNote.

Pure Python standard library (compatible with ``python3 -I``).
Verifies:
1. Single Source of Truth SHA-256 sync between repo root and skill viewer assets.
2. Default initialization Demo part IDs are strictly ['Jade', 'Amber'].
3. GLOSSARY.md declares all four frozen cross-module narrow contracts.
4. Pure offline / zero external package dependencies and safe frontend DOM sinks.
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Iterable, List, Tuple


ROOT = Path(__file__).resolve().parent.parent

SYNC_PAIRS: Tuple[Tuple[str, str], ...] = (
    ("index.html", "skill/formnote/assets/viewer/index.html"),
    ("vendor/solid-tools.js", "skill/formnote/assets/viewer/vendor/solid-tools.js"),
    ("vendor/three.min.js", "skill/formnote/assets/viewer/vendor/three.min.js"),
    ("vendor/three-LICENSE", "skill/formnote/assets/viewer/vendor/three-LICENSE"),
)

EXPECTED_DEFAULT_DEMO: List[str] = ["Jade", "Amber"]

FORBIDDEN_DEPENDENCY_FILES: Tuple[str, ...] = (
    "package.json",
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "requirements.txt",
    "pyproject.toml",
    "Pipfile",
    "poetry.lock",
)

PYTHON_RUNTIME_FILES: Tuple[str, ...] = (
    "build_viewer.py",
    "skill/formnote/scripts/plan.py",
)

FRONTEND_RUNTIME_FILES: Tuple[str, ...] = (
    "index.html",
    "vendor/solid-tools.js",
    "skill/formnote/assets/viewer/index.html",
    "skill/formnote/assets/viewer/vendor/solid-tools.js",
)

EXTERNAL_URL_RE = re.compile(
    r"(?:https?://|(?:src|href)\s*=\s*['\"]//)",
    re.IGNORECASE,
)

UNSAFE_DOM_SINKS_RE = re.compile(
    r"\b(?:outerHTML|insertAdjacentHTML|document\.write)\b"
)

INNER_HTML_ASSIGN_RE = re.compile(
    r"(?P<target>[A-Za-z_$][\w$.]*)\s*\.\s*innerHTML\s*(?:\+?=)\s*(?P<rhs>[^;\n]+)"
)

UNTRUSTED_INTERPOLATION_TOKENS: Tuple[str, ...] = (
    "filename",
    "file.name",
    ".note",
    "note)",
    "part.id",
    "part.name",
    "modelKey",
    "location.",
    "JSON.parse",
    ".value",
    "prompt(",
    "decodeURI",
)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_sha256_sync(root: Path = ROOT) -> List[str]:
    errors: List[str] = []
    for src_rel, dst_rel in SYNC_PAIRS:
        src = root / src_rel
        dst = root / dst_rel
        if not src.is_file():
            errors.append(f"Missing source file: {src_rel}")
            continue
        if not dst.is_file():
            errors.append(f"Missing synced artifact: {dst_rel}")
            continue
        src_hash = sha256_file(src)
        dst_hash = sha256_file(dst)
        if src_hash != dst_hash:
            errors.append(
                f"SHA-256 mismatch: {src_rel} ({src_hash[:12]}) != {dst_rel} ({dst_hash[:12]})"
            )
    return errors


def verify_default_demo(root: Path = ROOT) -> List[str]:
    errors: List[str] = []
    pattern = re.compile(r"^const DEFAULT=(\[.*\]);$", re.M)
    for rel in ("index.html", "skill/formnote/assets/viewer/index.html"):
        path = root / rel
        if not path.is_file():
            errors.append(f"Missing viewer HTML: {rel}")
            continue
        text = path.read_text(encoding="utf-8")
        matches = pattern.findall(text)
        if len(matches) != 1:
            errors.append(f"{rel}: expected exactly 1 DEFAULT declaration, found {len(matches)}")
            continue
        try:
            items = json.loads(matches[0])
        except json.JSONDecodeError as exc:
            errors.append(f"{rel}: invalid JSON in DEFAULT: {exc}")
            continue
        ids = [item.get("id") for item in items if isinstance(item, dict)]
        if ids != EXPECTED_DEFAULT_DEMO:
            errors.append(f"{rel}: DEFAULT IDs {ids!r} != expected {EXPECTED_DEFAULT_DEMO!r}")
    return errors


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", text)


def verify_glossary_contracts(root: Path = ROOT) -> List[str]:
    errors: List[str] = []
    glossary_path = root / "GLOSSARY.md"
    if not glossary_path.is_file():
        return ["Missing GLOSSARY.md"]

    raw = glossary_path.read_text(encoding="utf-8")
    if not raw.strip():
        return ["GLOSSARY.md is empty"]

    compact = _compact(raw)
    checks: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
        (
            "Float32 safe boolean tolerance (max(4e-9,8*ULP) and |origin|<=1e4mm)",
            ("Float32", "max(4e-9,8*ULP)", "|origin|<=1e4mm"),
        ),
        (
            "Lossless rotation matrix state",
            ("无损旋转", "基准网格", "正交旋转矩阵"),
        ),
        (
            "3D preview wireframe interface",
            ("60fps", "3D线框", "box", "cylinder"),
        ),
        (
            "plan.py --baseline contract",
            ("plan.py", "--baseline", "modelKey", "units", "space", "partId"),
        ),
    )

    for label, required_tokens in checks:
        missing = [tok for tok in required_tokens if tok not in compact]
        if missing:
            errors.append(f"GLOSSARY.md missing {label} tokens: {missing}")

    return errors


def _iter_imported_roots(tree: ast.AST) -> Iterable[str]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name.split(".", 1)[0]
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                yield node.module.split(".", 1)[0]


def verify_offline_and_security(root: Path = ROOT) -> List[str]:
    errors: List[str] = []

    # 1. No external package manager manifests
    for manifest in FORBIDDEN_DEPENDENCY_FILES:
        if (root / manifest).exists():
            errors.append(f"Forbidden external dependency manifest present: {manifest}")

    # 2. Python runtime scripts use only stdlib
    stdlib = set(sys.stdlib_module_names)
    for rel in PYTHON_RUNTIME_FILES:
        path = root / rel
        if not path.is_file():
            errors.append(f"Missing Python runtime file: {rel}")
            continue
        source = path.read_text(encoding="utf-8")
        try:
            tree = ast.parse(source, filename=rel)
        except SyntaxError as exc:
            errors.append(f"{rel}: syntax error: {exc}")
            continue
        for mod in _iter_imported_roots(tree):
            if mod not in stdlib:
                errors.append(f"{rel}: non-stdlib import detected: {mod}")
        if EXTERNAL_URL_RE.search(source):
            errors.append(f"{rel}: external URL detected")

    # 3. Frontend runtime files: no CDN/external URLs and no unsafe innerHTML patterns
    for rel in FRONTEND_RUNTIME_FILES:
        path = root / rel
        if not path.is_file():
            errors.append(f"Missing frontend runtime file: {rel}")
            continue
        text = path.read_text(encoding="utf-8")

        for match in EXTERNAL_URL_RE.finditer(text):
            line_no = text.count("\n", 0, match.start()) + 1
            errors.append(f"{rel}:{line_no}: external/CDN URL detected: {match.group(0)!r}")

        for match in UNSAFE_DOM_SINKS_RE.finditer(text):
            line_no = text.count("\n", 0, match.start()) + 1
            errors.append(f"{rel}:{line_no}: forbidden DOM sink {match.group(0)!r}")

        for match in INNER_HTML_ASSIGN_RE.finditer(text):
            line_no = text.count("\n", 0, match.start()) + 1
            target = match.group("target")
            rhs = match.group("rhs")
            # Detect dynamic concatenation/interpolation of untrusted/external inputs
            has_dynamic = ("${" in rhs) or ("+" in rhs)
            if has_dynamic:
                lowered = rhs.lower()
                if any(tok.lower() in lowered for tok in UNTRUSTED_INTERPOLATION_TOKENS):
                    errors.append(
                        f"{rel}:{line_no}: untrusted input concatenated into {target}.innerHTML"
                    )
                elif target != "axes":
                    errors.append(
                        f"{rel}:{line_no}: disallowed dynamic innerHTML assignment on {target}"
                    )

    return errors


def main() -> int:
    checks = (
        ("SHA-256 single-source sync", verify_sha256_sync),
        ("Default Demo ['Jade', 'Amber']", verify_default_demo),
        ("GLOSSARY.md 4 narrow contracts", verify_glossary_contracts),
        ("Offline zero-deps & DOM security", verify_offline_and_security),
    )

    all_errors: List[str] = []
    for name, fn in checks:
        errs = fn(ROOT)
        if errs:
            print(f"[FAIL] {name}")
            for err in errs:
                print(f"  - {err}")
            all_errors.extend(errs)
        else:
            print(f"[PASS] {name}")

    if all_errors:
        print(f"\nContract verification failed with {len(all_errors)} error(s).", file=sys.stderr)
        return 1

    print("\nAll repository contract checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
