"""Offline hygiene, zero-private-path, viewer closure, and plan.py CLI boundary tests.

Pure Python standard library (compatible with ``python3 -I``).
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path
from typing import List, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILL_DIR = REPO_ROOT / 'skill' / 'formnote'
VIEWER_DIR = SKILL_DIR / 'assets' / 'viewer'
BUILD_SCRIPT = REPO_ROOT / 'build_viewer.py'
PLAN_SCRIPT = SKILL_DIR / 'scripts' / 'plan.py'

SYNC_FILES: Tuple[str, ...] = (
    'index.html',
    'vendor/solid-tools.js',
    'vendor/three.min.js',
    'vendor/three-LICENSE',
)

PRIVATE_PATH_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ('linux_home_path', re.compile(r'/home/[A-Za-z0-9_.-]+', re.I)),
    ('macos_home_path', re.compile(r'/Users/[A-Za-z0-9_.-]+', re.I)),
    ('windows_drive_path', re.compile(r'[A-Za-z]:\\(?:Users|Projects|WorkBuddy)', re.I)),
    ('workbuddy_marker', re.compile(r'\bWorkBuddy\b', re.I)),
    ('parent_escape_code', re.compile(r'\broot\.parent\b')),
    ('private_v61_artifact', re.compile(r'V6_1_review_plus\.html|FormNote_Frame\.html')),
)

EXTERNAL_URL_RE = re.compile(
    r'(?:https?://|(?:src|href)\s*=\s*[\'"]//|file://)',
    re.IGNORECASE,
)

# Third-party minified Three.js bundle contains upstream deprecation/doc URLs in comments/warnings.
EXTERNAL_URL_EXEMPT_RELPATHS = frozenset({
    'skill/formnote/assets/viewer/vendor/three.min.js',
})


class _AssetRefParser(HTMLParser):
    """Extract all src/href resource references from HTML tags."""

    def __init__(self) -> None:
        super().__init__()
        self.refs: List[Tuple[str, str, str]] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, str | None]]) -> None:
        for attr, value in attrs:
            if attr.lower() in ('src', 'href') and value is not None:
                self.refs.append((tag.lower(), attr.lower(), value.strip()))


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as fh:
        for chunk in iter(lambda: fh.read(65536), b''):
            digest.update(chunk)
    return digest.hexdigest()


def run_plan_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, '-I', str(PLAN_SCRIPT), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def make_review(
    *,
    filename: str = 'assembly_v1.glb',
    model_key: str = 'a1b2c3d4',
    units: str = 'mm',
    space: str = 'assembled-before-review-translation',
    part_ids: Tuple[object, ...] = ('Jade', 'Amber'),
    annotations: list | None = None,
    boxes: list | None = None,
    measurements: list | None = None,
) -> dict:
    return {
        'schema': 'cad-review/2',
        'filename': filename,
        'modelKey': model_key,
        'units': units,
        'space': space,
        'parts': [
            {'partId': pid, 'translation': [0, 0, 0], 'visible': True}
            for pid in part_ids
        ],
        'annotations': [] if annotations is None else annotations,
        'boxes': [] if boxes is None else boxes,
        'measurements': [] if measurements is None else measurements,
    }


def _iter_skill_and_build_text_files() -> List[Path]:
    files = [BUILD_SCRIPT]
    for path in sorted(SKILL_DIR.rglob('*')):
        if not path.is_file():
            continue
        if '__pycache__' in path.parts or path.suffix == '.pyc':
            continue
        files.append(path)
    return files


class SkillOfflineHygieneTest(unittest.TestCase):
    """Gate 1 & 2: zero private paths, zero external CDN/HTTP links, and offline viewer closure."""

    def test_no_hardcoded_private_paths_in_skill_or_build_script(self) -> None:
        violations: List[str] = []
        for path in _iter_skill_and_build_text_files():
            rel = path.relative_to(REPO_ROOT).as_posix()
            text = path.read_text(encoding='utf-8', errors='replace')
            for label, pattern in PRIVATE_PATH_PATTERNS:
                for match in pattern.finditer(text):
                    line_no = text.count('\n', 0, match.start()) + 1
                    violations.append(f'{rel}:{line_no}: [{label}] {match.group(0)!r}')
        self.assertEqual(violations, [], 'Private external path dependency detected:\n' + '\n'.join(violations))

    def test_no_external_http_or_cdn_references_in_owned_skill_files(self) -> None:
        violations: List[str] = []
        for path in _iter_skill_and_build_text_files():
            rel = path.relative_to(REPO_ROOT).as_posix()
            if rel in EXTERNAL_URL_EXEMPT_RELPATHS:
                continue
            text = path.read_text(encoding='utf-8', errors='replace')
            for match in EXTERNAL_URL_RE.finditer(text):
                line_no = text.count('\n', 0, match.start()) + 1
                violations.append(f'{rel}:{line_no}: {match.group(0)!r}')
        self.assertEqual(violations, [], 'External HTTP/CDN/file URL detected:\n' + '\n'.join(violations))

    def test_viewer_html_relative_references_are_offline_and_self_contained(self) -> None:
        index_html = VIEWER_DIR / 'index.html'
        self.assertTrue(index_html.is_file(), f'Missing packaged viewer: {index_html}')

        parser = _AssetRefParser()
        parser.feed(index_html.read_text(encoding='utf-8'))

        self.assertTrue(parser.refs, 'Expected offline local vendor script references in viewer index.html')

        viewer_root_resolved = VIEWER_DIR.resolve()
        normalized_targets: set[str] = set()

        for tag, attr, raw_ref in parser.refs:
            self.assertFalse(
                re.match(r'^(?:[a-z][a-z0-9+.-]*:|//|/)', raw_ref, re.I),
                f'Non-relative or external {tag}[{attr}] reference: {raw_ref!r}',
            )
            clean_ref = raw_ref.split('#', 1)[0].split('?', 1)[0]
            norm_rel = posixpath.normpath(clean_ref)
            self.assertFalse(
                norm_rel == '..' or norm_rel.startswith('../'),
                f'Parent directory traversal in {tag}[{attr}]: {raw_ref!r}',
            )
            resolved = (VIEWER_DIR / norm_rel).resolve()
            try:
                resolved.relative_to(viewer_root_resolved)
            except ValueError as exc:
                self.fail(f'{tag}[{attr}]={raw_ref!r} escapes {VIEWER_DIR}: {exc}')
            self.assertTrue(resolved.is_file(), f'Referenced local asset missing: {raw_ref!r} -> {resolved}')
            normalized_targets.add(norm_rel)

        self.assertIn('vendor/three.min.js', normalized_targets)
        self.assertIn('vendor/solid-tools.js', normalized_targets)

    def test_packaged_viewer_matches_root_source_sha256(self) -> None:
        for rel in SYNC_FILES:
            src = REPO_ROOT / rel
            dst = VIEWER_DIR / rel
            self.assertTrue(src.is_file(), f'Missing root source file: {rel}')
            self.assertTrue(dst.is_file(), f'Missing synced viewer file: {rel}')
            self.assertEqual(
                sha256_file(src),
                sha256_file(dst),
                f'SHA-256 mismatch between root {rel} and packaged viewer copy',
            )

    def test_build_viewer_check_and_sandbox_sync_isolated_mode(self) -> None:
        check_proc = subprocess.run(
            [sys.executable, '-I', str(BUILD_SCRIPT), '--check'],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(check_proc.returncode, 0, check_proc.stderr or check_proc.stdout)

        with tempfile.TemporaryDirectory() as tmp:
            sandbox = Path(tmp) / 'repo'
            sandbox.mkdir()
            shutil.copy2(BUILD_SCRIPT, sandbox / 'build_viewer.py')
            shutil.copy2(REPO_ROOT / 'VERSION', sandbox / 'VERSION')
            for rel in SYNC_FILES:
                src = REPO_ROOT / rel
                dst = sandbox / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)

            sync_proc = subprocess.run(
                [sys.executable, '-I', str(sandbox / 'build_viewer.py')],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(sync_proc.returncode, 0, sync_proc.stderr or sync_proc.stdout)

            sandbox_viewer = sandbox / 'skill' / 'formnote' / 'assets' / 'viewer'
            for rel in SYNC_FILES:
                self.assertEqual(
                    sha256_file(sandbox / rel),
                    sha256_file(sandbox_viewer / rel),
                    f'Sandbox sync SHA-256 mismatch for {rel}',
                )

            recheck_proc = subprocess.run(
                [sys.executable, '-I', str(sandbox / 'build_viewer.py'), '--check'],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(recheck_proc.returncode, 0, recheck_proc.stderr or recheck_proc.stdout)


class PlanCLIDefensiveBoundaryTest(unittest.TestCase):
    """Gate 3: python3 -I plan.py --baseline filename decoupling and invalid/oversized boundaries."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write_json(self, name: str, payload: object) -> Path:
        path = self.tmp_dir / name
        path.write_text(json.dumps(payload), encoding='utf-8')
        return path

    def test_baseline_filename_decoupling_allows_rename_with_notice(self) -> None:
        review = self.write_json('review.json', make_review(filename='reviewed/housing_rev1.3mf'))
        baseline = self.write_json('baseline.json', make_review(filename='candidate/housing_renamed.3mf'))

        proc = run_plan_cli('--baseline', str(baseline), '--', str(review))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout)
        self.assertEqual(out['schema'], 'formnote-plan/1')
        self.assertEqual(
            out['baseline'],
            'viewer_identity_matches_filename_differs_not_proof_of_provenance',
        )
        self.assertEqual(out['identity']['filename'], 'reviewed/housing_rev1.3mf')
        self.assertEqual(out['baselineFilename'], 'candidate/housing_renamed.3mf')
        self.assertEqual(len(out.get('warnings', [])), 1)
        self.assertIn('Note: Candidate baseline filename differs from review filename', proc.stderr)

    def test_baseline_rejects_core_identity_mismatches(self) -> None:
        review = self.write_json('review.json', make_review())
        cases = {
            'modelKey': make_review(model_key='ff00aa11'),
            'units': make_review(units='m'),
            'space': make_review(space='world'),
            'part_order': make_review(part_ids=('Amber', 'Jade')),
            'part_type': make_review(part_ids=(1, 2)),
            'part_extra': make_review(part_ids=('Jade', 'Amber', 'Extra')),
        }
        for label, payload in cases.items():
            with self.subTest(case=label):
                baseline = self.write_json(f'baseline_{label}.json', payload)
                proc = run_plan_cli('--baseline', str(baseline), '--', str(review))
                self.assertEqual(proc.returncode, 2)
                self.assertEqual(proc.stdout, '')
                self.assertTrue(proc.stderr.strip())

    def test_oversized_review_and_baseline_rejected_at_8mib_limit(self) -> None:
        oversized_review = self.tmp_dir / 'too_big_review.json'
        oversized_review.write_bytes(b'{' + b' ' * (8 * 1024**2) + b'}')

        proc_review = run_plan_cli('--', str(oversized_review))
        self.assertEqual(proc_review.returncode, 2)
        self.assertEqual(proc_review.stdout, '')
        self.assertIn('8 MiB', proc_review.stderr)

        valid_review = self.write_json('valid.json', make_review())
        oversized_baseline = self.tmp_dir / 'too_big_baseline.json'
        oversized_baseline.write_bytes(b'{' + b' ' * (8 * 1024**2) + b'}')

        proc_baseline = run_plan_cli('--baseline', str(oversized_baseline), '--', str(valid_review))
        self.assertEqual(proc_baseline.returncode, 2)
        self.assertEqual(proc_baseline.stdout, '')
        self.assertIn('8 MiB', proc_baseline.stderr)

    def test_invalid_json_syntax_duplicate_keys_non_finite_and_deep_nesting(self) -> None:
        malformed_cases = {
            'invalid_utf8': b'\xff\xfe\x00\x01',
            'truncated_json': b'{"schema":"cad-review/2"',
            'top_level_list': b'[{"schema":"cad-review/2"}]',
            'duplicate_key': b'{"schema":"cad-review/2","schema":"cad-review/2"}',
            'nan_value': (
                b'{"schema":"cad-review/2","filename":"a.stl","modelKey":"abcd1234",'
                b'"units":"mm","space":"assembled-before-review-translation",'
                b'"parts":[{"partId":"Jade","translation":[NaN,0,0],"visible":true}],'
                b'"annotations":[],"boxes":[],"measurements":[]}'
            ),
            'infinity_value': (
                b'{"schema":"cad-review/2","filename":"a.stl","modelKey":"abcd1234",'
                b'"units":"mm","space":"assembled-before-review-translation",'
                b'"parts":[{"partId":"Jade","translation":[Infinity,0,0],"visible":true}],'
                b'"annotations":[],"boxes":[],"measurements":[]}'
            ),
            'deep_nesting': b'[' * 2500 + b']' * 2500,
        }
        for label, raw in malformed_cases.items():
            with self.subTest(case=label):
                path = self.tmp_dir / f'{label}.json'
                path.write_bytes(raw)
                proc = run_plan_cli('--', str(path))
                self.assertEqual(proc.returncode, 2)
                self.assertEqual(proc.stdout, '')
                self.assertIn('Invalid or unreadable review:', proc.stderr)

    def test_directory_and_missing_path_rejected(self) -> None:
        proc_dir = run_plan_cli('--', str(self.tmp_dir))
        self.assertEqual(proc_dir.returncode, 2)
        self.assertEqual(proc_dir.stdout, '')
        self.assertIn('expected regular input file', proc_dir.stderr)

        missing = self.tmp_dir / 'does_not_exist.json'
        proc_missing = run_plan_cli('--', str(missing))
        self.assertEqual(proc_missing.returncode, 2)
        self.assertEqual(proc_missing.stdout, '')
        self.assertIn('expected regular input file', proc_missing.stderr)

    def test_invalid_semantic_payloads_rejected(self) -> None:
        bad_payloads = {
            'non_string_model_key': make_review(model_key=12345678),  # type: ignore[arg-type]
            'bad_model_key_hex': make_review(model_key='zzzzzzzz'),
            'empty_parts': make_review(part_ids=()),
            'bool_part_id': make_review(part_ids=(True,)),
            'unknown_box_part': make_review(
                boxes=[{'kind': 'cut', 'partId': 'Ghost', 'center': [0, 0, 0], 'size': [1, 1, 1]}]
            ),
            'non_positive_box_size': make_review(
                boxes=[{'kind': 'add', 'partId': 'Jade', 'center': [0, 0, 0], 'size': [1, 0, 1]}]
            ),
            'inconsistent_measurement': make_review(
                measurements=[{
                    'points': [
                        {'partId': 'Jade', 'xyz': [0, 0, 0]},
                        {'partId': 'Amber', 'xyz': [10, 0, 0]},
                    ],
                    'distance': 99.0,
                }]
            ),
            'overflow_assembled_distance': {
                'schema': 'cad-review/2',
                'filename': 'overflow.stl',
                'modelKey': 'deadbeef',
                'units': 'mm',
                'space': 'assembled-before-review-translation',
                'parts': [
                    {'partId': 'Jade', 'translation': [-1e308, 0, 0], 'visible': True},
                    {'partId': 'Amber', 'translation': [1e308, 0, 0], 'visible': True},
                ],
                'annotations': [],
                'boxes': [],
                'measurements': [{
                    'points': [
                        {'partId': 'Jade', 'xyz': [1e308, 0, 0]},
                        {'partId': 'Amber', 'xyz': [-1e308, 0, 0]},
                    ],
                    'distance': 0.0,
                }],
            },
        }
        for label, payload in bad_payloads.items():
            with self.subTest(case=label):
                path = self.write_json(f'bad_{label}.json', payload)
                proc = run_plan_cli('--', str(path))
                self.assertEqual(proc.returncode, 2)
                self.assertEqual(proc.stdout, '')
                self.assertTrue(proc.stderr.strip())

    def test_plan_module_rejects_overflow_assembled_distance_at_seam(self) -> None:
        spec = importlib.util.spec_from_file_location('formnote_plan_hygiene', PLAN_SCRIPT)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        payload = {
            'schema': 'cad-review/2',
            'filename': 'overflow.stl',
            'modelKey': 'deadbeef',
            'units': 'mm',
            'space': 'assembled-before-review-translation',
            'parts': [
                {'partId': 'Jade', 'translation': [-1e308, 0, 0], 'visible': True},
                {'partId': 'Amber', 'translation': [1e308, 0, 0], 'visible': True},
            ],
            'annotations': [],
            'boxes': [],
            'measurements': [{
                'points': [
                    {'partId': 'Jade', 'xyz': [1e308, 0, 0]},
                    {'partId': 'Amber', 'xyz': [-1e308, 0, 0]},
                ],
                'distance': 0.0,
            }],
        }
        with self.assertRaises(ValueError):
            mod.plan(payload)


if __name__ == '__main__':
    unittest.main()
