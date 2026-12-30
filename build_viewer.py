"""Validate the canonical public viewer, sync skill assets, and verify offline closure."""
from __future__ import annotations

import argparse
import hashlib
import json
import posixpath
import re
import sys
from html.parser import HTMLParser
from pathlib import Path
from typing import List, Tuple

SYNC_FILES: Tuple[str, ...] = (
    'index.html',
    'vendor/solid-tools.js',
    'vendor/three.min.js',
    'vendor/three-LICENSE',
)

EXPECTED_DEFAULT_DEMO: List[str] = ['Jade', 'Amber']
REQUIRED_LOCAL_SCRIPTS: Tuple[str, ...] = (
    'vendor/three.min.js',
    'vendor/solid-tools.js',
)
DEFAULT_PATTERN = re.compile(r'^const DEFAULT=(\[.*\]);$', re.M)
EXTERNAL_OR_ABS_REF_RE = re.compile(r'^(?:[a-z][a-z0-9+.-]*:|//|/)', re.I)
VERSION_FILE = 'VERSION'
SEMVER_RE = re.compile(r'^v(\d+)\.(\d+)\.(\d+)$')
APP_VERSION_RE = re.compile(r'(<span\b[^>]*\bid=["\']appVersion["\'][^>]*>)(.*?)(</span>)', re.S)


def read_version(root: Path) -> str:
    version_path = root / VERSION_FILE
    if not version_path.is_file():
        raise ValueError(f'Missing {VERSION_FILE} file: {version_path}')
    version = version_path.read_text(encoding='utf-8').strip()
    if not SEMVER_RE.match(version):
        raise ValueError(f'Invalid semantic version in {VERSION_FILE}: {version!r} (expected vMAJOR.MINOR.PATCH)')
    return version


def bump_semver(version: str, part: str) -> str:
    match = SEMVER_RE.match(version)
    if not match:
        raise ValueError(f'Invalid semantic version: {version!r}')
    major, minor, patch = (int(g) for g in match.groups())
    if part == 'major':
        return f'v{major + 1}.0.0'
    if part == 'minor':
        return f'v{major}.{minor + 1}.0'
    if part == 'patch':
        return f'v{major}.{minor}.{patch + 1}'
    raise ValueError(f'Unsupported bump part: {part!r}')


def extract_html_version(html_path: Path) -> str:
    if not html_path.is_file():
        raise ValueError(f'Missing HTML file: {html_path}')
    text = html_path.read_text(encoding='utf-8')
    matches = APP_VERSION_RE.findall(text)
    if len(matches) != 1:
        raise ValueError(f'Expected exactly one #appVersion span in {html_path}, found {len(matches)}')
    return matches[0][1].strip()


def write_html_version(html_path: Path, version: str) -> bool:
    text = html_path.read_text(encoding='utf-8')
    matches = APP_VERSION_RE.findall(text)
    if len(matches) != 1:
        raise ValueError(f'Expected exactly one #appVersion span in {html_path}, found {len(matches)}')
    if matches[0][1].strip() == version:
        return False
    updated = APP_VERSION_RE.sub(rf'\g<1>{version}\g<3>', text, count=1)
    html_path.write_text(updated, encoding='utf-8')
    return True


def verify_version_sync(root: Path) -> str:
    version = read_version(root)
    root_html = root / 'index.html'
    skill_html = root / 'skill/formnote/assets/viewer/index.html'
    root_ver = extract_html_version(root_html)
    skill_ver = extract_html_version(skill_html)
    mismatches: List[str] = []
    if root_ver != version:
        mismatches.append(f'index.html ({root_ver!r} != {version!r})')
    if skill_ver != version:
        mismatches.append(f'skill/formnote/assets/viewer/index.html ({skill_ver!r} != {version!r})')
    if mismatches:
        raise ValueError('Version sync check failed: ' + ', '.join(mismatches))
    return version


class _AssetRefParser(HTMLParser):
    """Collect relative/external src and href attributes from viewer HTML."""

    def __init__(self) -> None:
        super().__init__()
        self.refs: List[Tuple[str, str, str]] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, str | None]]) -> None:
        for attr, value in attrs:
            if attr.lower() in ('src', 'href') and value is not None:
                self.refs.append((tag.lower(), attr.lower(), value.strip()))


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def verify_public_demo(root: Path) -> List[str]:
    page = (root / 'index.html').read_text(encoding='utf-8')
    matches = DEFAULT_PATTERN.findall(page)
    if len(matches) != 1:
        raise ValueError(f'Expected exactly one DEFAULT declaration in index.html, found {len(matches)}')
    ids = [p['id'] for p in json.loads(matches[0])]
    if ids != EXPECTED_DEFAULT_DEMO:
        raise ValueError('Expected the public demo, not a private model')
    return ids


def verify_sync(root: Path) -> None:
    viewer_dir = root / 'skill/formnote/assets/viewer'
    mismatches: List[str] = []
    for rel in SYNC_FILES:
        src = root / rel
        dst = viewer_dir / rel
        if not src.is_file() or not dst.is_file():
            mismatches.append(f'{rel} (missing)')
            continue
        src_data = src.read_bytes()
        dst_data = dst.read_bytes()
        if src_data != dst_data or sha256_bytes(src_data) != sha256_bytes(dst_data):
            mismatches.append(
                f'{rel} (root={sha256_bytes(src_data)[:12]} != skill={sha256_bytes(dst_data)[:12]})'
            )
    if mismatches:
        raise ValueError('Dual-end static asset sync check failed: ' + ', '.join(mismatches))


def verify_offline_references(root: Path) -> List[str]:
    viewer_dir = (root / 'skill/formnote/assets/viewer').resolve()
    index_html = viewer_dir / 'index.html'
    if not index_html.is_file():
        raise ValueError(f'Missing packaged viewer HTML: {index_html}')

    parser = _AssetRefParser()
    parser.feed(index_html.read_text(encoding='utf-8'))

    resolved_relpaths: List[str] = []
    for tag, attr, raw_ref in parser.refs:
        if EXTERNAL_OR_ABS_REF_RE.match(raw_ref):
            raise ValueError(f'Disallowed external or absolute {tag}[{attr}] reference: {raw_ref!r}')
        clean_ref = raw_ref.split('#', 1)[0].split('?', 1)[0]
        norm_rel = posixpath.normpath(clean_ref)
        if norm_rel == '..' or norm_rel.startswith('../'):
            raise ValueError(f'Parent directory traversal in {tag}[{attr}] reference: {raw_ref!r}')
        target = (viewer_dir / norm_rel).resolve()
        try:
            target.relative_to(viewer_dir)
        except ValueError as exc:
            raise ValueError(f'Reference escapes viewer bundle root: {raw_ref!r}') from exc
        if not target.is_file():
            raise ValueError(f'Missing offline referenced asset: {raw_ref!r}')
        resolved_relpaths.append(norm_rel)

    missing_required = [req for req in REQUIRED_LOCAL_SCRIPTS if req not in resolved_relpaths]
    if missing_required:
        raise ValueError('Viewer HTML missing required offline vendor scripts: ' + ', '.join(missing_required))

    return resolved_relpaths


def sync_viewer(root: Path) -> None:
    viewer_dir = root / 'skill/formnote/assets/viewer'
    for rel in SYNC_FILES:
        src = root / rel
        dst = viewer_dir / rel
        data = src.read_bytes()
        dst.parent.mkdir(parents=True, exist_ok=True)
        if not dst.is_file() or dst.read_bytes() != data:
            dst.write_bytes(data)


def main(argv: List[str] | None = None, root: Path | None = None) -> int:
    repo_root = (root if root is not None else Path(__file__).resolve().parent)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--check',
        action='store_true',
        help='Verify sync, version parity, public demo, and offline viewer references without modifying files',
    )
    parser.add_argument(
        '--bump',
        choices=('patch', 'minor', 'major'),
        help='Bump VERSION (patch|minor|major), update root index.html #appVersion, and sync skill viewer assets',
    )
    args = parser.parse_args(argv)

    if args.check and args.bump:
        parser.error('--check cannot be combined with --bump')

    if args.check:
        verify_public_demo(repo_root)
        verify_version_sync(repo_root)
        verify_sync(repo_root)
        verify_offline_references(repo_root)
        return 0

    version = read_version(repo_root)
    if args.bump:
        version = bump_semver(version, args.bump)
        (repo_root / VERSION_FILE).write_text(f'{version}\n', encoding='utf-8')

    write_html_version(repo_root / 'index.html', version)
    verify_public_demo(repo_root)
    sync_viewer(repo_root)
    verify_version_sync(repo_root)
    verify_sync(repo_root)
    verify_offline_references(repo_root)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
