"""Check source coverage and guide dependencies before building a replacement batch."""
import argparse
from graphlib import TopologicalSorter
import json
from pathlib import Path


def interval(pair, limit, label):
    if (not isinstance(pair, list) or len(pair) != 2 or not all(type(v) is int for v in pair)
            or not 0 <= pair[0] < pair[1] <= limit):
        raise ValueError(f'{label} needs a nonempty integer range within [0, {limit}).')
    return tuple(pair)


def ranges(entries, total, label):
    result = []
    for pair in entries:
        start, end = interval(pair, total, label)
        if result and start < result[-1][1]:
            raise ValueError(f'{label} overlaps or is out of order at frame {start}.')
        if result and start == result[-1][1]:
            start = result.pop()[0]
        result.append((start, end))
    return result


def read_inspection(path):
    if path is None:
        return None
    value = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(value, dict):
        raise ValueError('Expected an inspection object.')
    return value


def check_inspection(inspection, total, timeline, original):
    shots = inspection.get('shots')
    if not isinstance(shots, list) or not shots:
        raise ValueError('Inspection needs a nonempty shots list.')
    cuts = {row['source'][0] for row in timeline}
    cursor, previous, untouched = 0, set(), []
    for shot in shots:
        if not isinstance(shot, dict):
            raise ValueError('Expected an inspected shot.')
        start, end = interval(shot.get('source'), total, 'shot')
        tracks = shot.get('selectedTracks')
        required = shot.get('requiredTimelineCut', False)
        if (start != cursor or type(required) is not bool or not isinstance(tracks, list)
                or not all(isinstance(t, str) and t.strip() for t in tracks)):
            raise ValueError(f'Invalid shot coverage or selectedTracks at {cursor}.')
        if (required or set(tracks) != previous) and start not in cuts:
            raise ValueError(f'Missing inspected timeline cut at {start}.')
        if not tracks:
            untouched.append([start, end])
        previous, cursor = set(tracks), end
    if cursor != total or ranges(untouched, total, 'shots') != original:
        raise ValueError('Inspected shot coverage or sourceOnly intervals differ from the plan.')


def check_canvas(plan):
    delivery = plan.get('delivery')
    if (not isinstance(delivery, dict) or type(delivery.get('fps')) is not int or delivery['fps'] != 24
            or any(type(delivery.get(k)) is not int or delivery[k] < 1 for k in ('width', 'height'))):
        raise ValueError('delivery needs 24 fps and positive integer width and height.')
    members = {row['id']: row for row in plan['segments']}
    anchors = set()
    for key, row in members.items():
        shot = row.get('shot')
        if not isinstance(shot, str) or not shot.strip():
            raise ValueError(f'{key} needs a shot identifier.')
        pictures = row.get('portraits')
        if (not isinstance(pictures, list) or not pictures or not all(type(i) is int and i > 0 for i in pictures)
                or len(set(pictures)) != len(pictures)):
            raise ValueError(f'{key} needs distinct positive indices in portraits.')
        if row['rawFrames'] < 107 or row['rawFrames'] % 17 != 5:
            raise ValueError(f'{key} needs an aligned FastH3 frame count.')
        if 'guide' in row:
            if members[row['guide']['segment']].get('shot') != shot:
                raise ValueError(f'{key} needs a donor from the same shot.')
        elif shot in anchors:
            raise ValueError(f'{shot} needs a single anchor.')
        else:
            anchors.add(shot)
    if sum(entry['owner'] == 'generated' for entry in plan['timeline']) != len(members):
        raise ValueError('Use one retained range per generated segment on the canvas.')


def validate_plan(plan, *, canvas=False, inspection=None):
    if not isinstance(plan, dict) or type(plan.get('totalFrames')) is not int or plan['totalFrames'] <= 0:
        raise ValueError('totalFrames must be a positive integer.')
    total = plan['totalFrames']
    for key in ('segments', 'timeline', 'sourceOnly'):
        if not isinstance(plan.get(key), list):
            raise ValueError(f'{key} must be a list.')
    windows = {}
    for row in plan['segments']:
        if not isinstance(row, dict) or not isinstance(row.get('id'), str) or not row['id'].strip():
            raise ValueError('Each segment needs a nonempty string id.')
        key = row['id']
        if key in windows:
            raise ValueError(f'Duplicate segment {key}.')
        start, end = interval(row.get('source'), total, key)
        raw = row.get('rawFrames')
        if type(raw) is not int or raw < end - start:
            raise ValueError(f'{key} rawFrames must cover its source.')
        reverse = row.get('reverseLimit', end - start)
        if type(reverse) is not int or reverse != end - start:
            raise ValueError(f'{key} reverseLimit must exclude padding and cover its source.')
        windows[key] = (start, end, raw)

    graph = TopologicalSorter()
    for row in plan['segments']:
        key = row['id']
        graph.add(key)
        if 'guide' not in row:
            continue
        guide = row['guide']
        donor = guide.get('segment') if isinstance(guide, dict) else None
        if not isinstance(donor, str) or donor not in windows:
            raise ValueError(f'{key} requires an existing guide segment.')
        frames = guide.get('frames')
        limit = min(360, windows[donor][2])
        if (not isinstance(frames, list) or len(frames) != 2 or frames[0] == frames[1]
                or not all(type(f) is int and 0 <= f < limit for f in frames)):
            raise ValueError(f'{key} needs two distinct guide frames in {donor} within [0, {limit}).')
        graph.add(key, donor)
    graph.prepare()

    cursor = 0
    copied = []
    used = set()
    for index, row in enumerate(plan['timeline']):
        if not isinstance(row, dict):
            raise ValueError(f'timeline[{index}] must be an object.')
        start, end = interval(row.get('source'), total, f'timeline[{index}]')
        if start != cursor:
            raise ValueError(f'timeline[{index}] starts at {start}, expected {cursor}.')
        cursor = end
        if row.get('owner') == 'source':
            if 'segment' in row or 'keep' in row:
                raise ValueError('Source intervals cannot select generated frames.')
            copied.append(row['source'])
            continue
        key = row.get('segment')
        if row.get('owner') != 'generated' or not isinstance(key, str) or key not in windows:
            raise ValueError(f'timeline[{index}] needs a source or a known generated segment.')
        left, right, raw = windows[key]
        keep = interval(row.get('keep'), raw, f'{key} keep')
        if not left <= start < end <= right or keep != (start - left, end - left):
            raise ValueError(f'{key} keep offsets must map to source [{start}, {end}) in playback order.')
        used.add(key)
    if cursor != total:
        raise ValueError(f'Timeline ends at {cursor}, expected {total}.')
    if ranges(copied, total, 'timeline') != ranges(plan['sourceOnly'], total, 'sourceOnly'):
        raise ValueError('Original footage must match sourceOnly exactly.')
    if not windows or used != windows.keys():
        raise ValueError('Use at least one generated segment and retain frames from each segment.')
    if canvas:
        check_canvas(plan)
    if inspection is not None:
        check_inspection(inspection, total, plan['timeline'], ranges(copied, total, 'timeline'))
    return total, len(plan['timeline'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('plan', type=Path)
    parser.add_argument('--canvas', action='store_true', help='Require executable grouped generation windows.')
    parser.add_argument('--inspection', type=Path, help='Independent JSON shot list to compare against the plan.')
    args = parser.parse_args()
    try:
        inspection = read_inspection(args.inspection)
        frames, count = validate_plan(json.loads(args.plan.read_text(encoding='utf-8')),
                                      canvas=args.canvas, inspection=inspection)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(dict(totalFrames=frames, intervals=count)))
