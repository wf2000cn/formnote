"""Seam contract tests for FormNote plan.py --baseline verification."""
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PLAN_SCRIPT = REPO_ROOT / 'skill' / 'formnote' / 'scripts' / 'plan.py'


def load_plan_module():
    spec = importlib.util.spec_from_file_location('formnote_plan', PLAN_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def make_review(
    *,
    filename='assembly_v1.glb',
    model_key='a1b2c3d4',
    units='mm',
    space='assembled-before-review-translation',
    part_ids=('Jade', 'Amber'),
):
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
        'annotations': [],
        'boxes': [],
        'measurements': [],
    }


def run_cli(*args):
    return subprocess.run(
        [sys.executable, '-I', str(PLAN_SCRIPT), *args],
        capture_output=True,
        text=True,
        check=False,
    )


class PlanBaselineCLITest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def write_json(self, name, payload):
        path = self.tmp_dir / name
        path.write_text(json.dumps(payload), encoding='utf-8')
        return path

    def test_isolated_mode_help_exits_zero(self):
        proc = run_cli('--help')
        self.assertEqual(proc.returncode, 0)
        self.assertIn('--baseline', proc.stdout)

    def test_exact_baseline_match_succeeds_without_filename_warning(self):
        review = self.write_json('review.json', make_review(filename='demo.glb'))
        baseline = self.write_json('baseline.json', make_review(filename='demo.glb'))

        proc = run_cli('--baseline', str(baseline), '--', str(review))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, '')
        out = json.loads(proc.stdout)
        self.assertEqual(out['schema'], 'formnote-plan/1')
        self.assertEqual(out['baseline'], 'viewer_identity_matches_not_proof_of_provenance')
        self.assertNotIn('warnings', out)
        self.assertNotIn('baselineFilename', out)

    def test_renamed_candidate_filename_passes_with_clear_notice(self):
        review = self.write_json('review.json', make_review(filename='orig/bracket_revA.glb'))
        baseline = self.write_json('baseline.json', make_review(filename='incoming/bracket_candidate_copy.glb'))

        proc = run_cli('--baseline', str(baseline), '--', str(review))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout)
        self.assertEqual(out['schema'], 'formnote-plan/1')
        self.assertEqual(out['identity']['filename'], 'orig/bracket_revA.glb')
        self.assertEqual(out['baselineFilename'], 'incoming/bracket_candidate_copy.glb')
        self.assertIn('filename_differs', out['baseline'])
        self.assertTrue(out.get('warnings'))
        notice = out['warnings'][0]
        self.assertIn('orig/bracket_revA.glb', notice)
        self.assertIn('incoming/bracket_candidate_copy.glb', notice)
        self.assertIn('filename', proc.stderr.lower())

    def test_model_key_mismatch_blocked_with_diagnostic(self):
        review = self.write_json('review.json', make_review(model_key='deadbeef'))
        baseline = self.write_json('baseline.json', make_review(model_key='cafebabe'))

        proc = run_cli('--baseline', str(baseline), '--', str(review))
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(proc.stdout, '')
        self.assertIn('modelKey', proc.stderr)

    def test_units_mismatch_blocked_with_diagnostic(self):
        review = self.write_json('review.json', make_review(units='mm'))
        baseline = self.write_json('baseline.json', make_review(units='cm'))

        proc = run_cli('--baseline', str(baseline), '--', str(review))
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(proc.stdout, '')
        self.assertTrue(proc.stderr.strip())

    def test_space_mismatch_blocked_with_diagnostic(self):
        review = self.write_json('review.json', make_review(space='assembled-before-review-translation'))
        baseline = self.write_json('baseline.json', make_review(space='post-review-translation'))

        proc = run_cli('--baseline', str(baseline), '--', str(review))
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(proc.stdout, '')
        self.assertTrue(proc.stderr.strip())

    def test_reordered_part_ids_blocked_with_diagnostic(self):
        review = self.write_json('review.json', make_review(part_ids=('Jade', 'Amber')))
        baseline = self.write_json('baseline.json', make_review(part_ids=('Amber', 'Jade')))

        proc = run_cli('--baseline', str(baseline), '--', str(review))
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(proc.stdout, '')
        self.assertIn('partId', proc.stderr)
        self.assertIn('order', proc.stderr.lower())

    def test_added_or_removed_part_ids_blocked_with_diagnostic(self):
        review = self.write_json('review.json', make_review(part_ids=('Jade', 'Amber')))
        baseline_extra = self.write_json('baseline_extra.json', make_review(part_ids=('Jade', 'Amber', 'Cobalt')))
        baseline_missing = self.write_json('baseline_missing.json', make_review(part_ids=('Jade',)))

        proc_extra = run_cli('--baseline', str(baseline_extra), '--', str(review))
        self.assertEqual(proc_extra.returncode, 2)
        self.assertEqual(proc_extra.stdout, '')
        self.assertIn('partId', proc_extra.stderr)

        proc_missing = run_cli('--baseline', str(baseline_missing), '--', str(review))
        self.assertEqual(proc_missing.returncode, 2)
        self.assertEqual(proc_missing.stdout, '')
        self.assertIn('partId', proc_missing.stderr)

    def test_part_id_type_mismatch_blocked(self):
        review = self.write_json('review.json', make_review(part_ids=(1, 2)))
        baseline = self.write_json('baseline.json', make_review(part_ids=('1', '2')))

        proc = run_cli('--baseline', str(baseline), '--', str(review))
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(proc.stdout, '')
        self.assertIn('partId', proc.stderr)

    def test_oversized_input_over_8mib_rejected(self):
        oversized = self.tmp_dir / 'oversized.json'
        oversized.write_bytes(b' ' * (8 * 1024**2 + 1))

        proc = run_cli('--', str(oversized))
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(proc.stdout, '')
        self.assertIn('8 MiB', proc.stderr)

    def test_oversized_baseline_over_8mib_rejected(self):
        review = self.write_json('review.json', make_review())
        oversized = self.tmp_dir / 'oversized_baseline.json'
        oversized.write_bytes(b' ' * (8 * 1024**2 + 1))

        proc = run_cli('--baseline', str(oversized), '--', str(review))
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(proc.stdout, '')
        self.assertIn('8 MiB', proc.stderr)

    def test_triage_mode_without_baseline_marks_not_checked(self):
        review = self.write_json('review.json', make_review())
        proc = run_cli('--', str(review))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout)
        self.assertEqual(out['baseline'], 'not_checked')

    def test_unicode_and_control_char_filenames_escaped_safely(self):
        review = self.write_json('review.json', make_review(filename='支架_v1.glb'))
        baseline = self.write_json('baseline.json', make_review(filename='candidate\ninjected.glb'))

        proc = run_cli('--baseline', str(baseline), '--', str(review))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout)
        self.assertEqual(out['identity']['filename'], '支架_v1.glb')
        self.assertEqual(out['baselineFilename'], 'candidate\ninjected.glb')
        self.assertEqual(len(proc.stderr.strip().splitlines()), 1)


class PlanVerifyBaselineSeamTest(unittest.TestCase):
    def setUp(self):
        self.mod = load_plan_module()

    def test_verify_baseline_enforces_units_and_space_directly(self):
        review_plan = self.mod.plan(make_review(filename='a.glb'))
        baseline_units = self.mod.plan(make_review(filename='b.glb'))
        baseline_units['identity']['units'] = 'inch'

        with self.assertRaisesRegex(ValueError, 'units'):
            self.mod.verify_baseline(review_plan, baseline_units)

        baseline_space = self.mod.plan(make_review(filename='b.glb'))
        baseline_space['identity']['space'] = 'world-frame'

        with self.assertRaisesRegex(ValueError, 'space'):
            self.mod.verify_baseline(review_plan, baseline_space)

    def test_verify_baseline_decouples_filename_only(self):
        review_plan = self.mod.plan(make_review(filename='rev1.glb'))
        baseline_plan = self.mod.plan(make_review(filename='candidate_renamed.glb'))

        res = self.mod.verify_baseline(review_plan, baseline_plan)
        self.assertFalse(res['filenameMatches'])
        self.assertEqual(res['baselineFilename'], 'candidate_renamed.glb')
        self.assertIn('rev1.glb', res['notice'])
        self.assertIn('candidate_renamed.glb', res['notice'])


if __name__ == '__main__':
    unittest.main()
