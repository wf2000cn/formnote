"""Seam contract tests for FormNote plan.py arrows and targetDistance extensions."""
import importlib.util
import json
import math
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
    parts=None,
    annotations=None,
    boxes=None,
    measurements=None,
    arrows=None,
):
    payload = {
        'schema': 'cad-review/2',
        'filename': filename,
        'modelKey': model_key,
        'units': 'mm',
        'space': 'assembled-before-review-translation',
        'parts': parts if parts is not None else [
            {'partId': 'Jade', 'translation': [0, 0, 0], 'visible': True},
            {'partId': 'Amber', 'translation': [0, 0, 0], 'visible': True},
        ],
        'annotations': annotations if annotations is not None else [],
        'boxes': boxes if boxes is not None else [],
        'measurements': measurements if measurements is not None else [],
    }
    if arrows is not None:
        payload['arrows'] = arrows
    return payload


def make_measurement(p1=(0, 0, 0), p2=(10, 0, 0), part1='Jade', part2='Amber', target_distance=...):
    m = {
        'points': [
            {'partId': part1, 'xyz': list(p1)},
            {'partId': part2, 'xyz': list(p2)},
        ],
        'distance': math.dist(p1, p2),
    }
    if target_distance is not ...:
        m['targetDistance'] = target_distance
    return m


def make_arrow(
    *,
    arrow_id=1,
    part_id='Jade',
    xyz=(1, 2, 3),
    direction=(1, 0, 0),
    distance=5.0,
    note='Shift flange +X by 5 mm',
):
    return {
        'id': arrow_id,
        'partId': part_id,
        'xyz': list(xyz),
        'direction': list(direction),
        'distance': distance,
        'note': note,
    }


def run_cli(*args):
    return subprocess.run(
        [sys.executable, '-I', str(PLAN_SCRIPT), *args],
        capture_output=True,
        text=True,
        check=False,
    )


class PlanReviewExtensionsUnitTest(unittest.TestCase):
    def setUp(self):
        self.mod = load_plan_module()

    def test_legacy_json_without_arrows_or_target_distance_stays_compatible(self):
        review = make_review(measurements=[make_measurement((0, 0, 0), (12, 0, 0))])
        out = self.mod.plan(review)
        self.assertEqual(out['schema'], 'formnote-plan/1')
        self.assertEqual(len(out['proposals']), 1)
        prop = out['proposals'][0]
        self.assertEqual(prop['kind'], 'verify_distance')
        self.assertAlmostEqual(prop['reviewDistance'], 12.0)
        self.assertAlmostEqual(prop['assembledDistance'], 12.0)
        self.assertNotIn('targetDistance', prop)
        self.assertNotIn('deltaToTarget', prop)

    def test_arrows_emits_propose_directional_move(self):
        inv_sqrt3 = 1.0 / math.sqrt(3.0)
        review = make_review(
            annotations=[{'id': 1, 'partId': 'Jade', 'xyz': [0, 0, 0], 'note': 'pin 1'}],
            arrows=[
                make_arrow(arrow_id=1, part_id='Jade', xyz=(1, 2, 3), direction=(1, 0, 0), distance=4.5, note='Move +X'),
                make_arrow(arrow_id=2, part_id='Amber', xyz=(0, 0, 0), direction=(inv_sqrt3, inv_sqrt3, inv_sqrt3), distance=2, note=''),
                make_arrow(arrow_id=3, part_id='Amber', xyz=(2, 0, 0), direction=(0.5774, 0.5774, 0.5774), distance=1.25, note='Rounded unit'),
            ],
        )
        out = self.mod.plan(review)
        moves = [p for p in out['proposals'] if p['kind'] == 'propose_directional_move']
        self.assertEqual(len(moves), 3)

        self.assertEqual(moves[0], {
            'kind': 'propose_directional_move',
            'arrowId': 1,
            'anchor': {'partId': 'Jade', 'xyz': [1, 2, 3]},
            'direction': [1, 0, 0],
            'distance': 4.5,
            'untrustedNote': 'Move +X',
        })
        self.assertEqual(moves[1]['arrowId'], 2)
        self.assertEqual(moves[1]['untrustedNote'], '')
        self.assertEqual(moves[2]['arrowId'], 3)

    def test_empty_arrows_array_emits_no_directional_moves(self):
        out = self.mod.plan(make_review(arrows=[]))
        self.assertEqual(out['proposals'], [])

    def test_arrows_rejects_non_list(self):
        review = make_review()
        review['arrows'] = {'id': 1}
        with self.assertRaisesRegex(ValueError, 'arrows'):
            self.mod.plan(review)

    def test_arrows_rejects_invalid_id_or_duplicate_id(self):
        for bad_id in (0, -1, 1.5, True, '1'):
            with self.subTest(bad_id=bad_id):
                review = make_review(arrows=[make_arrow(arrow_id=bad_id)])
                with self.assertRaises(ValueError):
                    self.mod.plan(review)

        dup_review = make_review(arrows=[make_arrow(arrow_id=7), make_arrow(arrow_id=7)])
        with self.assertRaises(ValueError):
            self.mod.plan(dup_review)

    def test_arrows_rejects_non_unit_direction(self):
        for bad_dir in ([0, 0, 0], [2, 0, 0], [1, 1, 0], [0.5, 0, 0], [0.99, 0, 0]):
            with self.subTest(bad_dir=bad_dir):
                review = make_review(arrows=[make_arrow(direction=bad_dir)])
                with self.assertRaisesRegex(ValueError, 'unit vector'):
                    self.mod.plan(review)

    def test_arrows_rejects_invalid_distance(self):
        for bad_dist in (0, -3.5, True, False, '5', None, float('nan'), float('inf')):
            with self.subTest(bad_dist=bad_dist):
                review = make_review(arrows=[make_arrow(distance=bad_dist)])
                with self.assertRaisesRegex(ValueError, 'distance'):
                    self.mod.plan(review)

    def test_arrows_rejects_invalid_note_or_unknown_part(self):
        for bad_note in (None, 123, ['a']):
            with self.subTest(bad_note=bad_note):
                review = make_review(arrows=[make_arrow(note=bad_note)])
                with self.assertRaisesRegex(ValueError, 'note'):
                    self.mod.plan(review)

        unknown_part = make_review(arrows=[make_arrow(part_id='MissingPart')])
        with self.assertRaisesRegex(ValueError, 'unknown part'):
            self.mod.plan(unknown_part)

    def test_measurement_target_distance_and_delta_to_target(self):
        review = make_review(
            measurements=[
                make_measurement((0, 0, 0), (10, 0, 0), target_distance=12.5),
                make_measurement((0, 0, 0), (10, 0, 0), target_distance=7.0),
                make_measurement((0, 0, 0), (10, 0, 0), target_distance=0),
                make_measurement((0, 0, 0), (10, 0, 0)),
            ]
        )
        out = self.mod.plan(review)
        props = [p for p in out['proposals'] if p['kind'] == 'verify_distance']
        self.assertEqual(len(props), 4)

        self.assertAlmostEqual(props[0]['targetDistance'], 12.5)
        self.assertAlmostEqual(props[0]['deltaToTarget'], 2.5)

        self.assertAlmostEqual(props[1]['targetDistance'], 7.0)
        self.assertAlmostEqual(props[1]['deltaToTarget'], -3.0)

        self.assertEqual(props[2]['targetDistance'], 0)
        self.assertAlmostEqual(props[2]['deltaToTarget'], -10.0)

        self.assertNotIn('targetDistance', props[3])
        self.assertNotIn('deltaToTarget', props[3])

    def test_measurement_rejects_invalid_target_distance(self):
        for bad_target in (-0.01, -5, True, False, '10', None, float('nan'), float('inf')):
            with self.subTest(bad_target=bad_target):
                review = make_review(
                    measurements=[make_measurement((0, 0, 0), (10, 0, 0), target_distance=bad_target)]
                )
                with self.assertRaisesRegex(ValueError, 'targetDistance'):
                    self.mod.plan(review)


class PlanReviewExtensionsCLITest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def write_json(self, name, payload):
        path = self.tmp_dir / name
        path.write_text(json.dumps(payload), encoding='utf-8')
        return path

    def test_cli_isolated_mode_outputs_arrows_and_delta_to_target(self):
        review_path = self.write_json(
            'review.json',
            make_review(
                measurements=[make_measurement((0, 0, 0), (8, 0, 0), target_distance=10.0)],
                arrows=[make_arrow(arrow_id=1, direction=(0, 1, 0), distance=2.5, note='Clearance +Y')],
            ),
        )
        baseline_path = self.write_json('baseline.json', make_review())

        proc = run_cli('--baseline', str(baseline_path), '--', str(review_path))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout)
        self.assertEqual(out['schema'], 'formnote-plan/1')
        self.assertEqual(out['baseline'], 'viewer_identity_matches_not_proof_of_provenance')

        by_kind = {p['kind']: p for p in out['proposals']}
        self.assertIn('verify_distance', by_kind)
        self.assertAlmostEqual(by_kind['verify_distance']['targetDistance'], 10.0)
        self.assertAlmostEqual(by_kind['verify_distance']['deltaToTarget'], 2.0)

        self.assertIn('propose_directional_move', by_kind)
        self.assertEqual(by_kind['propose_directional_move']['arrowId'], 1)
        self.assertEqual(by_kind['propose_directional_move']['direction'], [0, 1, 0])
        self.assertEqual(by_kind['propose_directional_move']['distance'], 2.5)
        self.assertEqual(by_kind['propose_directional_move']['untrustedNote'], 'Clearance +Y')

    def test_cli_isolated_mode_rejects_bad_arrow_with_exit_code_2(self):
        review_path = self.write_json(
            'bad_arrow.json',
            make_review(arrows=[make_arrow(direction=(3, 4, 0))]),
        )
        proc = run_cli('--', str(review_path))
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(proc.stdout, '')
        self.assertIn('unit vector', proc.stderr)


if __name__ == '__main__':
    unittest.main()
