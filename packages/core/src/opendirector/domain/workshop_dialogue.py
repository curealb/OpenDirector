"""Keep acoustic candidates separate from verified speaker instructions."""

from collections import Counter
import math
import re


LONG_SPEECH_CANDIDATE_SECONDS = 6
VISIBLE_SPEECH_OVERLAP_MS = 1500


def dialogue_review_windows(intervals):
    windows = []
    for start, end in intervals:
        count = max(1, math.ceil((end - start) / 2 - 1e-8))
        bounds = [round(start + (end - start) * i / count, 3) for i in range(count)] + [end]
        windows.extend(dict(start=a, end=b, needsAudioConfirmation=end - start >= LONG_SPEECH_CANDIDATE_SECONDS)
                       for a, b in zip(bounds, bounds[1:]))
    return [dict(windowId=index, **window) for index, window in enumerate(windows, 1)]


def _has_visual_evidence(value, available, start, end, *, quiet=False):
    if not isinstance(value, list) or not 3 <= len(value) <= len(available):
        return False
    samples = set()
    for time in value:
        if type(time) not in (int, float) or not start - .001 <= time <= end + .001:
            return False
        found = next((frame for frame in available if abs(frame - time) <= .001), None)
        if found is None:
            return False
        samples.add(found)
    samples = sorted(samples)
    span = end - start
    minimum_span = span * .60 if quiet else min(.25, span * .45)
    maximum_gap = .60 if quiet else .42
    return (len(samples) >= 3 and samples[-1] - samples[0] >= minimum_span
            and all(b - a <= maximum_gap for a, b in zip(samples, samples[1:])))


def checked_dialogue_timeline(windows, assignments, mappings, samples, *, heard_audio=False):
    people = {label: mapping for mapping in mappings for label in mapping.get('sourceLabels', [mapping['label']])}
    supplied = ([item for item in assignments if isinstance(item, dict) and type(item.get('windowId')) is int]
                if isinstance(assignments, list) else [])
    counts = Counter(item['windowId'] for item in supplied)
    by_window = {item['windowId']: item for item in supplied if counts[item['windowId']] == 1}
    timeline = []
    for window in windows:
        ident, start, end = window['windowId'], window['start'], window['end']
        item = by_window.get(ident, {})
        label = item.get('sourceLabel')
        if isinstance(label, str):
            label = label.strip().removeprefix('[').removesuffix(']')
        audio = item.get('audioEvidence') if heard_audio else None
        speech = audio == 'speech'
        visible = item.get('visualEvidence')
        visual = _has_visual_evidence(item.get('frameTimes'), samples.get(ident, ()), start, end, quiet=visible == 'quiet')
        apparent_speech = (visual and visible == 'speaking' and audio != 'no_dialogue'
                           and (speech or not window['needsAudioConfirmation']))
        match = None
        if apparent_speech and isinstance(label, str) and label in people:
            match = people[label]
            status = 'onscreen'
        elif speech and visual and visible == 'quiet' and item.get('offscreenEvidence') in ('continued_across_cut', 'narration'):
            status = 'offscreen'
        elif speech or apparent_speech:
            status = 'speech_unassigned'
        elif visual and visible == 'quiet':
            status = 'quiet_on_screen'
        else:
            status = 'uncertain'
        timeline.append(dict(windowId=ident, start=start, end=end, status=status,
                             sourceObjectId=match['sourceObjectId'] if match else None,
                             sourceLabel=match['label'] if match else None))
    return timeline


def observed_visible_speech(observations, mappings, samples, *, candidates=()):
    """Validate the model's continuous visible turns against the source frames."""
    people = {label: mapping for mapping in mappings for label in mapping.get('sourceLabels', [mapping['label']])}
    if not isinstance(observations, list) or not samples:
        return []
    samples = {round(time * 1000) for time in samples}
    last_sample = max(samples) / 1000
    candidate_bounds = [(round(start * 1000), round(end * 1000)) for start, end in candidates]
    turns = {}
    for item in observations:
        if not isinstance(item, dict) or not isinstance(item.get('sourceLabel'), str):
            continue
        person = people.get(item['sourceLabel'].strip().removeprefix('[').removesuffix(']'))
        start, end, times = item.get('startSeconds'), item.get('endSeconds'), item.get('frameTimes')
        if not person or not isinstance(times, list) or not 3 <= len(times) <= len(samples):
            continue
        if any(type(time) not in (int, float) or not 0 <= time <= last_sample + .001 for time in (start, end, *times)):
            continue
        start, end = round(start * 1000), round(end * 1000)
        cited = sorted({round(time * 1000) for time in times})
        if (len(cited) < 3 or cited[0] != start or cited[-1] != end or not samples.issuperset(cited)
                or any(b - a > 420 for a, b in zip(cited, cited[1:]))):
            continue
        if candidate_bounds and not any(first <= start < end <= last for first, last in candidate_bounds):
            continue
        key = (start, end, person['sourceObjectId'])
        turns[key] = dict(start=start / 1000, end=end / 1000, sourceObjectId=person['sourceObjectId'],
                          sourceLabel=person['label'], frameTimes=[time / 1000 for time in cited])
    return sorted(turns.values(), key=lambda turn: (turn['start'], turn['end'], turn['sourceLabel']))


def intersect_dialogue_timeline(intervals, turns):
    """Use the overlap for long turns and the audio bounds for short majorities."""
    timeline = []
    for start, end in intervals:
        span = round(end * 1000) - round(start * 1000)
        intersections = []
        for turn in turns:
            first, last = max(start, turn['start']), min(end, turn['end'])
            overlap = round(last * 1000) - round(first * 1000)
            if overlap <= 0:
                continue
            intersections.append(dict(start=first, end=last, sourceLabel=turn['sourceLabel'],
                                      sourceObjectId=turn['sourceObjectId'], status='onscreen',
                                      passes=overlap > VISIBLE_SPEECH_OVERLAP_MS or overlap * 2 > span))
        accepted = []
        for cue in intersections:
            if not cue['passes'] or any(
                    other['sourceObjectId'] != cue['sourceObjectId']
                    and other['start'] < cue['end'] and cue['start'] < other['end']
                    for other in intersections):
                continue
            clean = {key: value for key, value in cue.items() if key != 'passes'}
            if round(cue['end'] * 1000) - round(cue['start'] * 1000) <= VISIBLE_SPEECH_OVERLAP_MS:
                clean.update(start=start, end=end)
            accepted.append(clean)
        if not accepted:
            timeline.append(dict(start=start, end=end, status='preserve_source',
                                 sourceObjectId=None, sourceLabel=None))
            continue
        chronological = sorted(accepted, key=lambda cue: (cue['start'], cue['end']))
        merged = [chronological[0]]
        for cue in chronological[1:]:
            previous = merged[-1]
            if previous['sourceObjectId'] == cue['sourceObjectId'] and cue['start'] <= previous['end']:
                previous['end'] = max(previous['end'], cue['end'])
            else:
                merged.append(cue)
        timeline.extend(merged)
    return timeline


SPEECH_CLAIM = re.compile(
    r'说话|开口|发言|对白|口型|嘴(?:巴|唇)?(?:张|开|动|合)|讲话|说了|接话|说完|边说|发声|答话|'
    r'\b(?:speak(?:s|ing)?|spoke|talk(?:s|ing)?|said|says?|utters?|dialogue|lip[ -]?sync|'
    r'mouth (?:opens?|opening|moves?|moving)|replies|answers aloud)\b', re.I)


def visual_action(value):
    """Keep non-speech clauses; the dialogue timeline owns vocal actions."""
    if not SPEECH_CLAIM.search(value):
        return value
    parts = re.split(r'([，；。！？,.!?;]+)', value)
    return ''.join(clause + separator for clause, separator in zip(parts[::2], [*parts[1::2], ''])
                   if not SPEECH_CLAIM.search(clause)).strip(' ，。；,;')
