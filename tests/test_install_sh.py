"""Isolated contract tests for install.sh symlink deployment and SKILL.md/README.md guidance.

Pure Python standard library (compatible with ``python3 -I``).
All symlink operations are isolated via FORMNOTE_BIN_DIR / FORMNOTE_SKILLS_DIR in temp dirs.
"""

from __future__ import annotations

import os
import re
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Dict, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
INSTALL_SCRIPT = REPO_ROOT / "install.sh"
CLI_SRC = REPO_ROOT / "bin" / "formnote"
SKILL_SRC = REPO_ROOT / "skill" / "formnote"
SKILL_MD = SKILL_SRC / "SKILL.md"
README_MD = REPO_ROOT / "README.md"


class InstallScriptTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.bin_dir = self.tmp_dir / "custom_bin"
        self.skills_dir = self.tmp_dir / "custom_skills"
        self.fake_home = self.tmp_dir / "fake_home"
        self.fake_home.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run_install(
        self,
        *args: str,
        extra_env: Optional[Dict[str, str]] = None,
        cwd: Optional[Path] = None,
        include_bin_in_path: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env["HOME"] = str(self.fake_home)
        env["FORMNOTE_BIN_DIR"] = str(self.bin_dir)
        env["FORMNOTE_SKILLS_DIR"] = str(self.skills_dir)
        base_path = env.get("PATH", "/usr/bin:/bin")
        if include_bin_in_path:
            env["PATH"] = f"{self.bin_dir}:{base_path}"
        else:
            parts = [p for p in base_path.split(":") if p and p != str(self.bin_dir)]
            env["PATH"] = ":".join(parts)
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [str(INSTALL_SCRIPT), *args],
            cwd=str(cwd or REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_install_script_is_executable_and_has_no_hardcoded_host_paths(self) -> None:
        self.assertTrue(INSTALL_SCRIPT.is_file(), "Missing install.sh at repo root")
        mode = INSTALL_SCRIPT.stat().st_mode
        self.assertTrue(bool(mode & stat.S_IXUSR), "install.sh must be executable")
        text = INSTALL_SCRIPT.read_text(encoding="utf-8")
        for pattern in (r"/home/[A-Za-z0-9._-]+", r"/Users/[A-Za-z0-9._-]+", r"WorkBuddy"):
            self.assertIsNone(re.search(pattern, text, re.I), f"Forbidden path in install.sh: {pattern}")

    def test_default_install_idempotent_check_and_uninstall(self) -> None:
        # 1. Install into fresh env-overridden dirs (not in PATH -> should warn)
        proc = self._run_install(include_bin_in_path=False)
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        self.assertIn("not currently in your PATH", proc.stdout)

        cli_dst = self.bin_dir / "formnote"
        skill_dst = self.skills_dir / "formnote"
        self.assertTrue(cli_dst.is_symlink())
        self.assertTrue(skill_dst.is_symlink())
        self.assertEqual(cli_dst.resolve(), CLI_SRC.resolve())
        self.assertEqual(skill_dst.resolve(), SKILL_SRC.resolve())

        # 2. Idempotent re-install with bin_dir in PATH -> no PATH warning
        proc2 = self._run_install(include_bin_in_path=True)
        self.assertEqual(proc2.returncode, 0, proc2.stderr or proc2.stdout)
        self.assertNotIn("not currently in your PATH", proc2.stdout)

        # 3. --check passes
        chk = self._run_install("--check", include_bin_in_path=True)
        self.assertEqual(chk.returncode, 0, chk.stderr or chk.stdout)
        self.assertIn("health check passed", chk.stdout)

        # 4. Symlinked CLI actually works from an unrelated working directory
        cli_proc = subprocess.run(
            [str(cli_dst), "plan", "--help"],
            cwd=str(self.tmp_dir),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(cli_proc.returncode, 0, cli_proc.stderr or cli_proc.stdout)
        self.assertIn("--baseline", cli_proc.stdout)

        # 5. --uninstall cleanly removes both symlinks
        un = self._run_install("--uninstall")
        self.assertEqual(un.returncode, 0, un.stderr or un.stdout)
        self.assertFalse(cli_dst.exists() or cli_dst.is_symlink())
        self.assertFalse(skill_dst.exists() or skill_dst.is_symlink())

        # 6. --check fails after uninstall
        chk_after = self._run_install("--check")
        self.assertNotEqual(chk_after.returncode, 0)

        # 7. Second --uninstall is a clean no-op
        un2 = self._run_install("--uninstall")
        self.assertEqual(un2.returncode, 0, un2.stderr or un2.stdout)

    def test_default_home_paths_when_env_vars_unset(self) -> None:
        env = os.environ.copy()
        env["HOME"] = str(self.fake_home)
        env.pop("FORMNOTE_BIN_DIR", None)
        env.pop("FORMNOTE_SKILLS_DIR", None)

        proc = subprocess.run(
            [str(INSTALL_SCRIPT)],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        self.assertEqual((self.fake_home / ".local" / "bin" / "formnote").resolve(), CLI_SRC.resolve())
        self.assertEqual((self.fake_home / ".agents" / "skills" / "formnote").resolve(), SKILL_SRC.resolve())

        chk = subprocess.run(
            [str(INSTALL_SCRIPT), "--check"],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(chk.returncode, 0, chk.stderr or chk.stdout)

    def test_refuses_to_overwrite_existing_regular_file_or_directory(self) -> None:
        self.bin_dir.mkdir(parents=True)
        self.skills_dir.mkdir(parents=True)
        regular_cli = self.bin_dir / "formnote"
        regular_cli.write_text("#!/bin/sh\necho custom\n", encoding="utf-8")

        real_skill_dir = self.skills_dir / "formnote"
        real_skill_dir.mkdir()
        marker = real_skill_dir / "keep.txt"
        marker.write_text("keep", encoding="utf-8")

        proc = self._run_install()
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("Refusing to overwrite", proc.stderr)
        self.assertFalse(regular_cli.is_symlink())
        self.assertEqual(regular_cli.read_text(encoding="utf-8"), "#!/bin/sh\necho custom\n")
        self.assertFalse(real_skill_dir.is_symlink())
        self.assertTrue(marker.is_file())

        # --uninstall must also preserve non-symlink files/dirs
        un = self._run_install("--uninstall")
        self.assertEqual(un.returncode, 0, un.stderr or un.stdout)
        self.assertTrue(regular_cli.is_file())
        self.assertTrue(marker.is_file())

    def test_check_fails_and_uninstall_preserves_foreign_symlinks(self) -> None:
        self.bin_dir.mkdir(parents=True)
        self.skills_dir.mkdir(parents=True)

        other_bin = self.tmp_dir / "other_formnote"
        other_bin.write_text("#!/bin/sh\n", encoding="utf-8")
        other_bin.chmod(0o755)
        other_skill = self.tmp_dir / "other_skill"
        other_skill.mkdir()

        cli_dst = self.bin_dir / "formnote"
        skill_dst = self.skills_dir / "formnote"
        cli_dst.symlink_to(other_bin)
        skill_dst.symlink_to(other_skill)

        # --check must fail because symlinks point elsewhere
        chk = self._run_install("--check")
        self.assertNotEqual(chk.returncode, 0)
        self.assertIn("points elsewhere", chk.stderr)

        # --uninstall must NOT delete foreign symlinks
        un = self._run_install("--uninstall")
        self.assertEqual(un.returncode, 0, un.stderr or un.stdout)
        self.assertTrue(cli_dst.is_symlink())
        self.assertEqual(cli_dst.resolve(), other_bin.resolve())
        self.assertTrue(skill_dst.is_symlink())
        self.assertEqual(skill_dst.resolve(), other_skill.resolve())

    def test_help_and_unknown_option(self) -> None:
        help_proc = self._run_install("--help")
        self.assertEqual(help_proc.returncode, 0)
        self.assertIn("FORMNOTE_BIN_DIR", help_proc.stdout)
        self.assertIn("FORMNOTE_SKILLS_DIR", help_proc.stdout)

        bad_proc = self._run_install("--does-not-exist")
        self.assertEqual(bad_proc.returncode, 2)
        self.assertIn("Unknown option", bad_proc.stderr)

    def test_skill_md_and_readme_document_global_cli_workflow(self) -> None:
        skill_text = SKILL_MD.read_text(encoding="utf-8")
        readme_text = README_MD.read_text(encoding="utf-8")

        for token in ("formnote view", "formnote plan", "--no-open", "127.0.0.1:18765"):
            self.assertIn(token, skill_text, f"SKILL.md missing {token!r}")
            self.assertIn(token, readme_text, f"README.md missing {token!r}")

        for token in ("./install.sh", "--check", "--uninstall", "FORMNOTE_BIN_DIR", "FORMNOTE_SKILLS_DIR"):
            self.assertIn(token, readme_text, f"README.md missing {token!r}")


if __name__ == "__main__":
    unittest.main()
