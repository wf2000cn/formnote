"""Build a read-only CAD revision proposal from a FormNote review."""
import argparse
import json
import math
import re
import sys
from pathlib import Path


def require(ok, message):
    if not ok:
        raise ValueError(message)


def unique(pairs):
    out = dict(pairs)
    require(len(out) == len(pairs), 'duplicate JSON key')
    return out


def load(path):
    require(path.is_file(), 'expected regular input file')
    with path.open('rb') as f:
        data = f.read(8 * 1024**2 + 1)
    require(len(data) <= 8 * 1024**2, 'review exceeds 8 MiB')
    return json.loads(data.decode('utf-8'), object_pairs_hook=unique,
                      parse_constant=lambda _: require(False, 'non-finite number'))


def number(v):
    return type(v) in (int, float) and math.isfinite(v)


def vector(v):
    require(isinstance(v, list) and len(v) == 3 and all(number(x) for x in v), 'expected finite XYZ vector')
    return v


def plan(d):
    require(isinstance(d, dict), 'expected JSON object')
    require(d['schema'] == 'cad-review/2' and d['units'] == 'mm' and
            d['space'] == 'assembled-before-review-translation', 'unsupported schema, units or coordinate frame')
    require(isinstance(d['filename'], str) and d['filename'] and isinstance(d['modelKey'], str) and
            re.fullmatch('[0-9a-f]{1,8}', d['modelKey']), 'invalid model identity')
    for field in ('parts', 'annotations', 'boxes', 'measurements'):
        require(isinstance(d[field], list), 'expected array: ' + field)
    parts, actions, seen, labels = {}, [], set(), set()
    for p in d['parts']:
        i = p['partId']
        require((isinstance(i, str) or (type(i) is int and abs(i) < 2**53)) and str(i) not in labels, 'invalid or ambiguous part ID')
        labels.add(str(i))
        t = vector(p['translation'])
        require(type(p['visible']) is bool, 'invalid visibility')
        parts[i] = {'partId': i, 'translation': t, 'visible': p['visible']}
        if any(t):
            actions.append(dict(kind='confirm_assembly_offset', partId=i, delta=t))
    require(parts, 'missing parts')

    def ref(obj):
        i = obj['partId']
        require(type(i) in (int, str) and i in parts, 'unknown part reference')
        return i

    def point(obj):
        return dict(partId=ref(obj), xyz=vector(obj['xyz']))

    for n in d['annotations']:
        i = n['id']
        require(type(i) is int and 0 < i < 2**53-1 and i not in seen and isinstance(n['note'], str), 'invalid annotation')
        seen.add(i)
        actions.append(dict(kind='inspect_surface', pinId=i, anchor=point(n), untrustedNote=n['note']))
    for b in d['boxes']:
        size = vector(b['size'])
        require(b['kind'] in ('add', 'cut') and min(size) > 0, 'invalid preview box')
        actions.append(dict(kind='propose_union' if b['kind'] == 'add' else 'propose_subtraction',
                            partId=ref(b), center=vector(b['center']), size=size))
    for m in d['measurements']:
        require(isinstance(m['points'], list) and len(m['points']) == 2, 'expected two measurement points')
        points = list(map(point, m['points']))
        world = [[v + t for v, t in zip(p['xyz'], parts[p['partId']]['translation'])] for p in points]
        distance = math.dist(*world)
        assembled = math.dist(*(p['xyz'] for p in points))
        require(number(m['distance']) and math.isfinite(distance) and math.isfinite(assembled) and
                math.isclose(distance, m['distance'], rel_tol=1e-8, abs_tol=1e-8), 'review distance inconsistent with translated points')
        proposal = dict(kind='verify_distance', points=points, reviewDistance=distance,
                        assembledDistance=assembled)
        if 'targetDistance' in m:
            target = m['targetDistance']
            require(number(target) and target >= 0, 'invalid targetDistance')
            delta = target - distance
            require(math.isfinite(delta), 'non-finite deltaToTarget')
            proposal['targetDistance'] = target
            proposal['deltaToTarget'] = delta
        actions.append(proposal)
    if 'arrows' in d:
        require(isinstance(d['arrows'], list), 'expected array: arrows')
        seen_arrows = set()
        for a in d['arrows']:
            require(isinstance(a, dict), 'invalid arrow')
            i = a['id']
            require(type(i) is int and 0 < i < 2**53 - 1 and i not in seen_arrows, 'invalid arrow')
            seen_arrows.add(i)
            direction = vector(a['direction'])
            norm = math.hypot(*direction)
            require(math.isfinite(norm) and math.isclose(norm, 1.0, rel_tol=1e-3, abs_tol=1e-3),
                    'arrow direction must be a unit vector')
            dist = a['distance']
            require(number(dist) and dist > 0, 'invalid arrow distance')
            note = a['note']
            require(isinstance(note, str), 'invalid arrow note')
            actions.append(dict(kind='propose_directional_move', arrowId=i, anchor=point(a),
                                direction=direction, distance=dist, untrustedNote=note))
    return dict(schema='formnote-plan/1', identity={k: d[k] for k in ('filename', 'modelKey', 'units', 'space')},
                parts=list(parts.values()), proposals=actions, baseline='not_checked',
                gates=['Map each typed part ID to a source CAD body and confirm frame and scale.',
                       'Confirm note intent, offsets, box features and tolerances with owner. Visibility is not deletion.',
                       'Modify a copy only after approval; regenerate mesh and check dimensions, interference and fit.'])


def verify_baseline(review_plan, baseline_plan):
    review_id = review_plan['identity']
    baseline_id = baseline_plan['identity']
    for field in ('modelKey', 'units', 'space'):
        require(
            review_id[field] == baseline_id[field],
            f'baseline {field} mismatch: review={review_id[field]!r}, baseline={baseline_id[field]!r}',
        )

    review_typed = [(type(p['partId']), p['partId']) for p in review_plan['parts']]
    baseline_typed = [(type(p['partId']), p['partId']) for p in baseline_plan['parts']]
    if review_typed != baseline_typed:
        if len(review_typed) == len(baseline_typed) and set(review_typed) == set(baseline_typed):
            raise ValueError('baseline partId order mismatch: ordered partId lists differ')
        raise ValueError('baseline partId list mismatch: partId sets or types differ')

    review_filename = review_id['filename']
    baseline_filename = baseline_id['filename']
    if review_filename == baseline_filename:
        return {
            'status': 'viewer_identity_matches_not_proof_of_provenance',
            'filenameMatches': True,
            'notice': None,
        }

    notice = (
        f'Candidate baseline filename differs from review filename '
        f'(review={ascii(review_filename)}, baseline={ascii(baseline_filename)}); '
        f'core identity (modelKey, units, space, ordered partId) matches.'
    )
    return {
        'status': 'viewer_identity_matches_filename_differs_not_proof_of_provenance',
        'filenameMatches': False,
        'reviewFilename': review_filename,
        'baselineFilename': baseline_filename,
        'notice': notice,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('review', type=Path)
    parser.add_argument('--baseline', type=Path, help='independent fresh viewer export from the candidate model')
    args = parser.parse_args()
    try:
        out = plan(load(args.review))
        if args.baseline is not None:
            other = plan(load(args.baseline))
            result = verify_baseline(out, other)
            out['baseline'] = result['status']
            if not result['filenameMatches']:
                out['baselineFilename'] = result['baselineFilename']
                out['warnings'] = [result['notice']]
                print('Note: ' + result['notice'], file=sys.stderr)
        print(json.dumps(out, ensure_ascii=True, allow_nan=False, indent=2))
    except (OSError, TypeError, KeyError, ValueError, OverflowError, RecursionError) as e:
        print('Invalid or unreadable review: ' + (str(e) if type(e) is ValueError else type(e).__name__), file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
