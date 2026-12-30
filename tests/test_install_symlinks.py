#!/usr/bin/env python3
"""Isolated end-to-end acceptance tests for Seam 7 install.sh symlink deployment lifecycle.

Pure Python 3 standard library (compatible with ``python3 -I``).
All installation, idempotent re-installation, ``--check`` verification, and
``--uninstall`` cleanup runs strictly inside temporary directories via
``HOME``, ``FORMNOTE_BIN_DIR``, and ``FORMNOTE_SKILLS_DIR``, never touching
the host user's real home directory.
"""

from __future__ import annotations

import os
import re
import socket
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


def _find_unused_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class InstallSymlinksTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="formnote-install-test-")
        self.tmp_dir = Path(self._tmp.name)
        self.fake_home = self.tmp_dir / "fake_home"
        self.fake_home.mkdir(parents=True, exist_ok=True)
        self.bin_dir = self.tmp_dir / "nested" / "bin dir with spaces"
        self.skills_dir = self.tmp_dir / "nested" / "skills dir with spaces"
        self.work_dir = self.tmp_dir / "unrelated_workdir"
        self.work_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run_install(
        self,
        *args: str,
        bin_dir: Optional[Path] = None,
        skills_dir: Optional[Path] = None,
        trailing_slash: bool = False,
        include_bin_in_path: bool = False,
        cwd: Optional[Path] = None,
        extra_env: Optional[Dict[str, str]] = None,
        unset_overrides: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        target_bin = self.bin_dir if bin_dir is None else bin_dir
        target_skills = self.skills_dir if skills_dir is None else skills_dir

        env = os.environ.copy()
        env["HOME"] = str(self.fake_home)
        if unset_overrides:
            env.pop("FORMNOTE_BIN_DIR", None)
            env.pop("FORMNOTE_SKILLS_DIR", None)
        else:
            env["FORMNOTE_BIN_DIR"] = (
                f"{target_bin}/" if trailing_slash else str(target_bin)
            )
            env["FORMNOTE_SKILLS_DIR"] = (
                f"{target_skills}/" if trailing_slash else str(target_skills)
            )

        base_path = env.get("PATH", "/usr/bin:/bin")
        parts = [p for p in base_path.split(":") if p and p != str(target_bin)]
        if include_bin_in_path:
            env["PATH"] = ":".join([str(target_bin), *parts])
        else:
            env["PATH"] = ":".join(parts)

        if extra_env:
            env.update(extra_env)

        return subprocess.run(
            [str(INSTALL_SCRIPT), *args],
            cwd=str(cwd or self.work_dir),
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )

    def test_full_install_idempotent_reinstall_check_and_uninstall_loop(self) -> None:
        cli_dst = self.bin_dir / "formnote"
        skill_dst = self.skills_dir / "formnote"

        # 0. Pre-install --check must fail when symlinks are absent
        pre_chk = self._run_install("--check")
        self.assertNotEqual(pre_chk.returncode, 0)
        self.assertIn("missing", pre_chk.stderr.lower())

        # 1. Fresh install from unrelated CWD into non-existent nested dirs with spaces & trailing slash
        #    (bin_dir absent from PATH -> should emit friendly PATH warning)
        inst1 = self._run_install(trailing_slash=True, include_bin_in_path=False)
        self.assertEqual(inst1.returncode, 0, inst1.stderr or inst1.stdout)
        self.assertIn("not currently in your PATH", inst1.stdout)
        self.assertTrue(cli_dst.is_symlink())
        self.assertTrue(skill_dst.is_symlink())
        self.assertEqual(cli_dst.resolve(), CLI_SRC.resolve())
        self.assertEqual(skill_dst.resolve(), SKILL_SRC.resolve())

        # Installed Skill symlink exposes SKILL.md, plan.py, and synced offline viewer
        linked_skill_md = skill_dst / "SKILL.md"
        linked_viewer = skill_dst / "assets" / "viewer" / "index.html"
        self.assertTrue(linked_skill_md.is_file())
        self.assertTrue((skill_dst / "scripts" / "plan.py").is_file())
        self.assertTrue(linked_viewer.is_file())
        self.assertEqual(linked_skill_md.read_bytes(), SKILL_MD.read_bytes())

        # 2. Idempotent re-install (default mode and explicit --install) with bin_dir in PATH
        for extra_args in ((), ("--install",)):
            reinst = self._run_install(*extra_args, include_bin_in_path=True)
            self.assertEqual(reinst.returncode, 0, reinst.stderr or reinst.stdout)
            self.assertNotIn("not currently in your PATH", reinst.stdout)
            self.assertTrue(cli_dst.is_symlink())
            self.assertTrue(skill_dst.is_symlink())
            self.assertEqual(cli_dst.resolve(), CLI_SRC.resolve())
            self.assertEqual(skill_dst.resolve(), SKILL_SRC.resolve())
            # ln -sfn (-n) must never create a nested formnote symlink inside skill/formnote
            self.assertFalse(
                (SKILL_SRC / "formnote").exists() or (SKILL_SRC / "formnote").is_symlink(),
                "Idempotent re-install must not create a nested symlink inside skill/formnote",
            )

        # 3. --check passes and suppresses PATH warning when bin_dir is in PATH
        chk = self._run_install("--check", include_bin_in_path=True)
        self.assertEqual(chk.returncode, 0, chk.stderr or chk.stdout)
        self.assertIn("health check passed", chk.stdout)
        self.assertNotIn("not currently in your PATH", chk.stdout)

        # 4. Deployed CLI symlink works cleanly from an unrelated working directory
        help_proc = subprocess.run(
            [str(cli_dst), "--help"],
            cwd=str(self.work_dir),
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(help_proc.returncode, 0, help_proc.stderr or help_proc.stdout)
        for subcmd in ("view", "plan", "serve", "status"):
            self.assertIn(subcmd, help_proc.stdout)

        plan_help = subprocess.run(
            [str(cli_dst), "plan", "--help"],
            cwd=str(self.work_dir),
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(plan_help.returncode, 0, plan_help.stderr or plan_help.stdout)
        self.assertIn("--baseline", plan_help.stdout)

        unused_port = _find_unused_loopback_port()
        status_proc = subprocess.run(
            [str(cli_dst), "status", "--host", "127.0.0.1", "--port", str(unused_port)],
            cwd=str(self.work_dir),
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertNotEqual(status_proc.returncode, 0)

        # 5. --uninstall removes both symlinks cleanly
        uninst1 = self._run_install("--uninstall")
        self.assertEqual(uninst1.returncode, 0, uninst1.stderr or uninst1.stdout)
        self.assertFalse(cli_dst.exists() or cli_dst.is_symlink())
        self.assertFalse(skill_dst.exists() or skill_dst.is_symlink())

        # 6. --check fails after uninstall
        post_chk = self._run_install("--check")
        self.assertNotEqual(post_chk.returncode, 0)

        # 7. Repeated --uninstall is a clean idempotent no-op
        uninst2 = self._run_install("--uninstall")
        self.assertEqual(uninst2.returncode, 0, uninst2.stderr or uninst2.stdout)

    def test_idempotent_reinstall_heals_broken_and_foreign_symlinks(self) -> None:
        self.bin_dir.mkdir(parents=True, exist_ok=True)
        self.skills_dir.mkdir(parents=True, exist_ok=True)

        cli_dst = self.bin_dir / "formnote"
        skill_dst = self.skills_dir / "formnote"

        # Broken CLI symlink and foreign Skill directory symlink
        cli_dst.symlink_to(self.tmp_dir / "nonexistent_target")
        foreign_dir = self.tmp_dir / "foreign_skill_dir"
        foreign_dir.mkdir()
        skill_dst.symlink_to(foreign_dir)

        # --check must fail on broken & drifted symlinks
        chk_bad = self._run_install("--check")
        self.assertNotEqual(chk_bad.returncode, 0)
        self.assertIn("broken", chk_bad.stderr.lower())
        self.assertIn("points elsewhere", chk_bad.stderr.lower())

        # Default install cleanly heals both symlinks via ln -sfn without touching foreign_dir
        heal = self._run_install(include_bin_in_path=True)
        self.assertEqual(heal.returncode, 0, heal.stderr or heal.stdout)
        self.assertEqual(cli_dst.resolve(), CLI_SRC.resolve())
        self.assertEqual(skill_dst.resolve(), SKILL_SRC.resolve())
        self.assertTrue(foreign_dir.is_dir())

        # Explicit --install flag is also idempotent and passes --check
        inst2 = self._run_install("--install", include_bin_in_path=True)
        self.assertEqual(inst2.returncode, 0, inst2.stderr or inst2.stdout)
        self.assertEqual(self._run_install("--check", include_bin_in_path=True).returncode, 0)

    def test_cyclic_symlink_does_not_hang_check_or_uninstall(self) -> None:
        self.bin_dir.mkdir(parents=True, exist_ok=True)
        self.skills_dir.mkdir(parents=True, exist_ok=True)

        loop_a = self.bin_dir / "formnote"
        loop_b = self.tmp_dir / "loop_b"
        loop_a.symlink_to(loop_b)
        loop_b.symlink_to(loop_a)

        skill_dst = self.skills_dir / "formnote"
        skill_dst.symlink_to(SKILL_SRC)

        # Must terminate promptly (well within timeout) and report broken symlink
        chk = self._run_install("--check")
        self.assertNotEqual(chk.returncode, 0)
        self.assertIn("broken", chk.stderr.lower())

        # --uninstall preserves the cyclic foreign CLI symlink and removes only the repo skill symlink
        un = self._run_install("--uninstall")
        self.assertEqual(un.returncode, 0, un.stderr or un.stdout)
        self.assertTrue(loop_a.is_symlink())
        self.assertFalse(skill_dst.exists() or skill_dst.is_symlink())

    def test_atomic_refusal_on_non_symlink_conflict(self) -> None:
        self.bin_dir.mkdir(parents=True, exist_ok=True)
        self.skills_dir.mkdir(parents=True, exist_ok=True)

        # Case A: CLI target is a regular file, Skill target is empty -> refuse atomically
        cli_dst = self.bin_dir / "formnote"
        skill_dst = self.skills_dir / "formnote"
        cli_dst.write_text("#!/bin/sh\necho user-owned\n", encoding="utf-8")

        res_a = self._run_install()
        self.assertNotEqual(res_a.returncode, 0)
        self.assertIn("Refusing to overwrite", res_a.stderr)
        self.assertFalse(cli_dst.is_symlink())
        self.assertEqual(cli_dst.read_text(encoding="utf-8"), "#!/bin/sh\necho user-owned\n")
        self.assertFalse(
            skill_dst.exists() or skill_dst.is_symlink(),
            "Install must fail atomically without partially creating the Skill symlink",
        )

        # --check must report non-symlink failure
        chk_a = self._run_install("--check")
        self.assertNotEqual(chk_a.returncode, 0)
        self.assertIn("not a symlink", chk_a.stderr.lower())

        # Case B: Skill target is a real directory, CLI target is empty -> refuse atomically
        cli_dst.unlink()
        skill_dst.mkdir()
        keep_file = skill_dst / "user_data.txt"
        keep_file.write_text("do-not-delete", encoding="utf-8")

        res_b = self._run_install()
        self.assertNotEqual(res_b.returncode, 0)
        self.assertIn("Refusing to overwrite", res_b.stderr)
        self.assertFalse(
            cli_dst.exists() or cli_dst.is_symlink(),
            "Install must fail atomically without partially creating the CLI symlink",
        )
        self.assertTrue(keep_file.is_file())

        # --uninstall must preserve real directory and files
        un = self._run_install("--uninstall")
        self.assertEqual(un.returncode, 0, un.stderr or un.stdout)
        self.assertTrue(keep_file.is_file())
        self.assertEqual(keep_file.read_text(encoding="utf-8"), "do-not-delete")

    def test_uninstall_preserves_foreign_symlinks_and_removes_only_repo_links(self) -> None:
        self.bin_dir.mkdir(parents=True, exist_ok=True)
        self.skills_dir.mkdir(parents=True, exist_ok=True)

        other_bin = self.tmp_dir / "other_cli"
        other_bin.write_text("#!/bin/sh\n", encoding="utf-8")
        other_bin.chmod(0o755)

        cli_dst = self.bin_dir / "formnote"
        skill_dst = self.skills_dir / "formnote"
        cli_dst.symlink_to(other_bin)
        skill_dst.symlink_to(SKILL_SRC)

        # Partial state: CLI points elsewhere, Skill points to this repo
        chk = self._run_install("--check")
        self.assertNotEqual(chk.returncode, 0)

        un = self._run_install("--uninstall")
        self.assertEqual(un.returncode, 0, un.stderr or un.stdout)
        # Foreign CLI symlink preserved; repo Skill symlink removed
        self.assertTrue(cli_dst.is_symlink())
        self.assertEqual(cli_dst.resolve(), other_bin.resolve())
        self.assertFalse(skill_dst.exists() or skill_dst.is_symlink())

    def test_default_home_paths_and_clean_uninstall(self) -> None:
        inst = self._run_install(unset_overrides=True)
        self.assertEqual(inst.returncode, 0, inst.stderr or inst.stdout)

        default_cli = self.fake_home / ".local" / "bin" / "formnote"
        default_skill = self.fake_home / ".agents" / "skills" / "formnote"
        self.assertTrue(default_cli.is_symlink())
        self.assertTrue(default_skill.is_symlink())
        self.assertEqual(default_cli.resolve(), CLI_SRC.resolve())
        self.assertEqual(default_skill.resolve(), SKILL_SRC.resolve())

        self.assertEqual(self._run_install("--check", unset_overrides=True).returncode, 0)

        un = self._run_install("--uninstall", unset_overrides=True)
        self.assertEqual(un.returncode, 0, un.stderr or un.stdout)
        self.assertFalse(default_cli.exists() or default_cli.is_symlink())
        self.assertFalse(default_skill.exists() or default_skill.is_symlink())
        self.assertNotEqual(self._run_install("--check", unset_overrides=True).returncode, 0)

    def test_script_permissions_cli_flags_and_offline_doc_hygiene(self) -> None:
        self.assertTrue(INSTALL_SCRIPT.is_file())
        self.assertTrue(bool(INSTALL_SCRIPT.stat().st_mode & stat.S_IXUSR))
        self.assertTrue(bool(CLI_SRC.stat().st_mode & stat.S_IXUSR))

        install_text = INSTALL_SCRIPT.read_text(encoding="utf-8")
        skill_text = SKILL_MD.read_text(encoding="utf-8")
        readme_text = README_MD.read_text(encoding="utf-8")

        for label, content in (
            ("install.sh", install_text),
            ("skill/formnote/SKILL.md", skill_text),
            ("README.md", readme_text),
        ):
            for forbidden in (r"/home/[A-Za-z0-9._-]+", r"/Users/[A-Za-z0-9._-]+", r"WorkBuddy"):
                self.assertIsNone(
                    re.search(forbidden, content, re.I),
                    f"Forbidden host/private path pattern found in {label}: {forbidden}",
                )

        # --help and unknown option exit codes
        help_res = self._run_install("--help")
        self.assertEqual(help_res.returncode, 0)
        for token in ("--check", "--uninstall", "FORMNOTE_BIN_DIR", "FORMNOTE_SKILLS_DIR"):
            self.assertIn(token, help_res.stdout)

        bad_res = self._run_install("--unknown-flag")
        self.assertEqual(bad_res.returncode, 2)
        self.assertIn("Unknown option", bad_res.stderr)

        # SKILL.md & README.md alignment
        for token in (
            "formnote view",
            "formnote plan",
            "formnote status",
            "formnote serve",
            "--no-open",
            "127.0.0.1:18765",
        ):
            self.assertIn(token, skill_text, f"SKILL.md missing {token!r}")
            self.assertIn(token, readme_text, f"README.md missing {token!r}")


if __name__ == "__main__":
    unittest.main()
