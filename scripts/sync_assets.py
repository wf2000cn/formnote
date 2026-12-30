#!/usr/bin/env python3
"""Dual-end static asset sync and SHA-256 verification script for FormNote.

Pure Python standard library (compatible with ``python3 -I``).
Single Source of Truth: repository root ``index.html`` and ``vendor/*``.
Target mirror: ``skill/formnote/assets/viewer/``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Dict, List, Tuple

SYNC_FILES: Tuple[str, ...] = (
    'index.html',
    'vendor/solid-tools.js',
    'vendor/three.min.js',
    'vendor/three-LICENSE',
)

EXPECTED_DEFAULT_DEMO: List[str] = ['Jade', 'Amber']
DEFAULT_PATTERN = re.compile(r'^const DEFAULT=(\[.*\]);$', re.M)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def validate_public_demo(root: Path) -> List[str]:
    index_path = root / 'index.html'
    if not index_path.is_file():
        raise FileNotFoundError(f'Missing canonical viewer: {index_path}')
    page = index_path.read_text(encoding='utf-8')
    matches = DEFAULT_PATTERN.findall(page)
    if len(matches) != 1:
        raise ValueError('Expected exactly one const DEFAULT=[...]; declaration in index.html')
    ids = [part['id'] for part in json.loads(matches[0])]
    if ids != EXPECTED_DEFAULT_DEMO:
        raise ValueError(f'Expected the public demo {EXPECTED_DEFAULT_DEMO}, got {ids}')
    return ids


def verify_sync(root: Path) -> Tuple[bool, List[Dict[str, object]]]:
    viewer_dir = root / 'skill/formnote/assets/viewer'
    results: List[Dict[str, object]] = []
    all_ok = True
    for rel in SYNC_FILES:
        src = root / rel
        dst = viewer_dir / rel
        if not src.is_file():
            all_ok = False
            results.append({'file': rel, 'status': 'missing_source', 'ok': False})
            continue
        src_bytes = src.read_bytes()
        src_hash = sha256_bytes(src_bytes)
        if not dst.is_file():
            all_ok = False
            results.append({
                'file': rel,
                'status': 'missing_target',
                'ok': False,
                'source_sha256': src_hash,
                'target_sha256': None,
            })
            continue
        dst_bytes = dst.read_bytes()
        dst_hash = sha256_bytes(dst_bytes)
        matched = (src_bytes == dst_bytes) and (src_hash == dst_hash)
        if not matched:
            all_ok = False
        results.append({
            'file': rel,
            'status': 'ok' if matched else 'mismatch',
            'ok': matched,
            'source_sha256': src_hash,
            'target_sha256': dst_hash,
        })
    return all_ok, results


def sync_viewer_assets(root: Path) -> Tuple[List[str], List[Dict[str, object]]]:
    viewer_dir = root / 'skill/formnote/assets/viewer'
    updated: List[str] = []
    for rel in SYNC_FILES:
        src = root / rel
        dst = viewer_dir / rel
        if not src.is_file():
            raise FileNotFoundError(f'Missing source asset: {src}')
        data = src.read_bytes()
        dst.parent.mkdir(parents=True, exist_ok=True)
        if not dst.is_file() or dst.read_bytes() != data:
            dst.write_bytes(data)
            updated.append(rel)
    ok, results = verify_sync(root)
    if not ok:
        raise RuntimeError(f'Post-sync SHA-256 verification failed: {results}')
    return updated, results


def main(argv: List[str] | None = None) -> int:
    root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(
        description='Sync and verify SHA-256 parity between root viewer assets and skill/formnote/assets/viewer/.'
    )
    parser.add_argument(
        '--check',
        action='store_true',
        help='Read-only verification mode; exit 1 if any asset is out of sync or DEFAULT demo is invalid.',
    )
    parser.add_argument(
        '--json',
        action='store_true',
        help='Emit machine-readable JSON summary.',
    )
    args = parser.parse_args(argv)

    try:
        demo_ids = validate_public_demo(root)
        if args.check:
            ok, results = verify_sync(root)
            updated: List[str] = []
        else:
            updated, results = sync_viewer_assets(root)
            ok = True
    except Exception as exc:
        if args.json:
            print(json.dumps({'ok': False, 'error': str(exc)}, ensure_ascii=True))
        else:
            print(f'[FAIL] {exc}', file=sys.stderr)
        return 1

    payload = {
        'ok': ok,
        'mode': 'check' if args.check else 'sync',
        'defaultDemo': demo_ids,
        'updated': updated,
        'files': results,
    }
    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=True))
    else:
        for item in results:
            tag = 'OK' if item['ok'] else 'FAIL'
            digest = str(item.get('source_sha256') or '-')[:12]
            print(f'[{tag}] {item["file"]} ({item["status"]}, sha256={digest})')
        if updated:
            print(f'Synced {len(updated)} file(s): {", ".join(updated)}')
        elif ok:
            print('All dual-end static assets are in sync.')
    return 0 if ok else 1


if __name__ == '__main__':
    raise SystemExit(main())
