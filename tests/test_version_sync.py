#!/usr/bin/env python3
"""Tests for VERSION single source of truth and build_viewer.py --bump / --check."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import build_viewer


def _make_temp_repo(base: Path) -> Path:
    repo = base / 'repo'
    repo.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / 'VERSION', repo / 'VERSION')
    shutil.copy2(ROOT / 'build_viewer.py', repo / 'build_viewer.py')
    for rel in build_viewer.SYNC_FILES:
        src = ROOT / rel
        dst = repo / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        skill_dst = repo / 'skill/formnote/assets/viewer' / rel
        skill_dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, skill_dst)
    return repo


class TestVersionSync(unittest.TestCase):
    def test_repo_version_is_v1_1_0_and_synced(self) -> None:
        version = build_viewer.read_version(ROOT)
        self.assertRegex(version, r'^v\d+\.\d+\.\d+$')
        self.assertEqual(build_viewer.extract_html_version(ROOT / 'index.html'), version)
        self.assertEqual(
            build_viewer.extract_html_version(ROOT / 'skill/formnote/assets/viewer/index.html'),
            version,
        )
        self.assertEqual(build_viewer.verify_version_sync(ROOT), version)

    def test_bump_semver_rules(self) -> None:
        self.assertEqual(build_viewer.bump_semver('v1.1.0', 'patch'), 'v1.1.1')
        self.assertEqual(build_viewer.bump_semver('v1.1.9', 'minor'), 'v1.2.0')
        self.assertEqual(build_viewer.bump_semver('v1.9.3', 'major'), 'v2.0.0')
        with self.assertRaises(ValueError):
            build_viewer.bump_semver('1.1.0', 'patch')
        with self.assertRaises(ValueError):
            build_viewer.bump_semver('v1.1.0', 'invalid')

    def test_cli_bump_patch_minor_major_in_isolated_python(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _make_temp_repo(Path(tmp))
            script = repo / 'build_viewer.py'

            current = build_viewer.read_version(repo)
            expected_patch = build_viewer.bump_semver(current, 'patch')
            expected_minor = build_viewer.bump_semver(expected_patch, 'minor')
            expected_major = build_viewer.bump_semver(expected_minor, 'major')

            for part, expected in (
                ('patch', expected_patch),
                ('minor', expected_minor),
                ('major', expected_major),
            ):
                proc = subprocess.run(
                    [sys.executable, '-I', str(script), '--bump', part],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)
                self.assertEqual((repo / 'VERSION').read_text(encoding='utf-8').strip(), expected)
                self.assertEqual(build_viewer.extract_html_version(repo / 'index.html'), expected)
                self.assertEqual(
                    build_viewer.extract_html_version(repo / 'skill/formnote/assets/viewer/index.html'),
                    expected,
                )
                check = subprocess.run(
                    [sys.executable, '-I', str(script), '--check'],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(check.returncode, 0, msg=check.stderr or check.stdout)

    def test_check_detects_version_drift_and_invalid_version(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _make_temp_repo(Path(tmp))
            script = repo / 'build_viewer.py'

            # Drift VERSION without syncing HTML -> --check must fail.
            (repo / 'VERSION').write_text('v1.2.3\n', encoding='utf-8')
            proc = subprocess.run(
                [sys.executable, '-I', str(script), '--check'],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(proc.returncode, 0)

            # Default build_viewer.py syncs root index.html and skill index.html from VERSION.
            sync_proc = subprocess.run(
                [sys.executable, '-I', str(script)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(sync_proc.returncode, 0, msg=sync_proc.stderr or sync_proc.stdout)
            self.assertEqual(build_viewer.verify_version_sync(repo), 'v1.2.3')

            # Drift only skill/formnote/assets/viewer/index.html -> --check must fail.
            skill_html = repo / 'skill/formnote/assets/viewer/index.html'
            build_viewer.write_html_version(skill_html, 'v9.9.9')
            drift_proc = subprocess.run(
                [sys.executable, '-I', str(script), '--check'],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(drift_proc.returncode, 0)

            # Malformed VERSION -> --check must fail.
            (repo / 'VERSION').write_text('not-a-version\n', encoding='utf-8')
            bad_proc = subprocess.run(
                [sys.executable, '-I', str(script), '--check'],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(bad_proc.returncode, 0)

    def test_check_and_bump_mutually_exclusive(self) -> None:
        proc = subprocess.run(
            [sys.executable, '-I', str(ROOT / 'build_viewer.py'), '--check', '--bump', 'patch'],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(proc.returncode, 0)


if __name__ == '__main__':
    unittest.main()
