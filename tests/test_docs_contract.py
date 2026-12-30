"""Automated documentation contract tests for FormNote.

Verifies contract alignment and zero private-path hygiene across:
- GLOSSARY.md
- README.md
- skill/formnote/SKILL.md

Pure Python standard library (compatible with ``python3 -I``).
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PLAN_SCRIPT = REPO_ROOT / "skill" / "formnote" / "scripts" / "plan.py"

DOC_PATHS = {
    "GLOSSARY.md": REPO_ROOT / "GLOSSARY.md",
    "README.md": REPO_ROOT / "README.md",
    "skill/formnote/SKILL.md": REPO_ROOT / "skill" / "formnote" / "SKILL.md",
}

FORBIDDEN_PATH_PATTERNS = (
    ("Linux home absolute path", re.compile(r"(?<![A-Za-z0-9_])/home/[A-Za-z0-9._-]+")),
    ("macOS Users absolute path", re.compile(r"(?<![A-Za-z0-9_])/Users/[A-Za-z0-9._-]+")),
    ("root home absolute path", re.compile(r"(?<![A-Za-z0-9_])/root/[A-Za-z0-9._-]+")),
    ("Windows drive absolute path", re.compile(r"\b[A-Za-z]:\\[^\s`'\"]+")),
    ("file:// URI", re.compile(r"file://", re.IGNORECASE)),
    ("WorkBuddy private path or brand", re.compile(r"\.?workbuddy", re.IGNORECASE)),
    ("External HTTP(S) URL", re.compile(r"https?://", re.IGNORECASE)),
)


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", text)


class DocsContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.docs = {}
        for rel, path in DOC_PATHS.items():
            if not path.is_file():
                raise AssertionError(f"Required contract document missing: {rel}")
            text = path.read_text(encoding="utf-8")
            if not text.strip():
                raise AssertionError(f"Required contract document is empty: {rel}")
            cls.docs[rel] = text

    def test_baseline_workflow_aligned_across_all_three_docs(self) -> None:
        required_tokens = (
            "python3 -I skill/formnote/scripts/plan.py",
            "--baseline",
            "modelKey",
            "units",
            "space",
            "partId",
            "cad-review/2",
            "formnote-plan/1",
            "assembled-before-review-translation",
            "viewer_identity_matches_filename_differs_not_proof_of_provenance",
            "baselineFilename",
            "warnings",
            "stderr",
            "Note: Candidate baseline filename differs from review filename",
        )
        ordered_part_id_re = re.compile(
            r"(?:有序[^。\n]*partId|ordered[^.\n]*partId)", re.IGNORECASE
        )
        exit_two_re = re.compile(r"(?:退出码[^0-9\n]*2|status\s+`?2`?)", re.IGNORECASE)

        for rel, text in self.docs.items():
            with self.subTest(doc=rel):
                for token in required_tokens:
                    self.assertIn(
                        token,
                        text,
                        f"{rel} is missing required --baseline workflow contract token: {token!r}",
                    )
                self.assertRegex(
                    text,
                    ordered_part_id_re,
                    f"{rel} must state ordered partId verification",
                )
                self.assertRegex(
                    text,
                    exit_two_re,
                    f"{rel} must document exit status 2 on mismatch/invalid input",
                )

    def test_security_and_resource_boundaries_aligned_across_all_three_docs(self) -> None:
        offline_re = re.compile(r"(?:离线|offline)", re.IGNORECASE)
        zero_dep_re = re.compile(
            r"(?:零(?:新增)?(?:外部|第三方)?依赖|zero\s+(?:external|third-party)\s+(?:dependencies|packages))",
            re.IGNORECASE,
        )
        eight_mib_re = re.compile(r"<=\s*8\s*MiB", re.IGNORECASE)
        single_part_limit_re = re.compile(r"<=\s*32,?000")
        assembly_limit_re = re.compile(r"<=\s*250,?000")
        max_parts_limit_re = re.compile(r"<=\s*2,?048")
        default_demo_re = re.compile(r"\[\s*['\"]Jade['\"]\s*,\s*['\"]Amber['\"]\s*\]")

        for rel, text in self.docs.items():
            with self.subTest(doc=rel):
                self.assertRegex(text, offline_re, f"{rel} must state offline execution")
                self.assertRegex(
                    text, zero_dep_re, f"{rel} must state zero external dependencies"
                )
                self.assertRegex(
                    text, eight_mib_re, f"{rel} must state <= 8 MiB input size limit"
                )
                self.assertRegex(
                    text,
                    single_part_limit_re,
                    f"{rel} must state <= 32,000 single-part triangle limit",
                )
                self.assertRegex(
                    text,
                    assembly_limit_re,
                    f"{rel} must state <= 250,000 assembly triangle limit",
                )
                self.assertRegex(
                    text,
                    max_parts_limit_re,
                    f"{rel} must state <= 2,048 max parts limit",
                )
                self.assertIn(
                    "innerHTML",
                    text,
                    f"{rel} must explicitly document the zero-innerHTML injection constraint",
                )
                self.assertIn(
                    "textContent",
                    text,
                    f"{rel} must recommend textContent / safe DOM APIs instead of innerHTML",
                )
                self.assertRegex(
                    text,
                    default_demo_re,
                    f"{rel} must document the default Demo ['Jade', 'Amber']",
                )

    def test_zero_private_or_absolute_paths_across_all_three_docs(self) -> None:
        for rel, text in self.docs.items():
            for label, pattern in FORBIDDEN_PATH_PATTERNS:
                with self.subTest(doc=rel, rule=label):
                    match = pattern.search(text)
                    self.assertIsNone(
                        match,
                        f"{rel} contains forbidden {label}: {match.group(0)!r}"
                        if match
                        else None,
                    )

    def test_docs_match_plan_py_implementation_constants(self) -> None:
        plan_source = PLAN_SCRIPT.read_text(encoding="utf-8")
        contract_literals = (
            "cad-review/2",
            "formnote-plan/1",
            "assembled-before-review-translation",
            "viewer_identity_matches_filename_differs_not_proof_of_provenance",
            "baselineFilename",
            "warnings",
            "Candidate baseline filename differs from review filename",
        )
        for literal in contract_literals:
            self.assertIn(
                literal,
                plan_source,
                f"plan.py is missing expected contract literal {literal!r}",
            )
            for rel, text in self.docs.items():
                self.assertIn(
                    literal,
                    text,
                    f"{rel} is out of sync with plan.py literal {literal!r}",
                )

        self.assertIn("8 * 1024**2", plan_source)
        for rel, text in self.docs.items():
            self.assertIn("8*1024**2", _compact(text), f"{rel} missing 8 * 1024**2 limit")


if __name__ == "__main__":
    unittest.main()
