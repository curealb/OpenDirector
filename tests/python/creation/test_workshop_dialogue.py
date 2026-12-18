import pytest

from opendirector.domain.workshop_dialogue import (
    dialogue_review_windows, checked_dialogue_timeline, intersect_dialogue_timeline, observed_visible_speech, visual_action,
)
from opendirector.integrations.workshop_prompt_writer import rewrite_h3_prompt
from opendirector.media import character_workshop as media


def test_visible_speech_requires_observed_endpoints_and_consecutive_evidence():
    frames = [7.083, 7.250, 7.417, 7.583, 7.792]
    people = [dict(label='C', sourceLabels=['A', 'C'], sourceObjectId='man')]
    observed = dict(startSeconds=frames[0], endSeconds=frames[-1], sourceLabel='[A]', frameTimes=frames)
    turns = observed_visible_speech([
        observed, dict(observed, sourceLabel='C'),
        dict(observed, startSeconds=6.133, endSeconds=7.86),
        dict(observed, frameTimes=[7.083, 7.400, 7.792]),
        dict(observed, frameTimes=[7.083, 7.250, 7.792]),
        dict(observed, sourceLabel='unmapped'),
    ], people, frames)
    assert len(turns) == 1
    assert turns[0]['frameTimes'] == frames
    assert turns[0]['sourceLabel'] == 'C'
    assert intersect_dialogue_timeline([(2.68, 13.04)], turns) == [
        dict(start=2.68, end=13.04, status='preserve_source', sourceLabel=None, sourceObjectId=None)]


def test_speaker_sheets_sample_only_original_candidate_ranges_within_the_image_budget(monkeypatch):
    times = [i / 24 for i in range(24 * 14)]
    candidates = [(0.6, 1.3), (2.68, 13.04), (13.16, 14.0)]

    def render(clip, timestamps, indices, width, height, page_size, columns):
        return [(b'frame sheet', tuple(timestamps[i] for i in indices[n:n + page_size]))
                for n in range(0, len(indices), page_size)]

    monkeypatch.setattr(media, 'render_frame_sheets', render)
    pages = media.timestamped_candidate_frames(None, {'times': times}, candidates, 2)
    assert len(pages) == 2
    grouped = [[], [], []]
    for _, page, groups in pages:
        for frame, group in zip(page, groups, strict=True):
            grouped[group - 1].append(frame)
    for picked, (start, end) in zip(grouped, candidates, strict=True):
        assert 3 <= len(picked) and sorted(set(picked)) == picked
        assert start <= picked[0] < start + 1/24
        assert end - 1/24 <= picked[-1] < end
    assert sum(map(len, grouped)) == 32


def test_visible_speech_cannot_join_frames_from_separate_candidate_excerpts():
    frames = [.1, .2, .3, .6, .7, .8]
    turns = [dict(startSeconds=.1, endSeconds=.8, frameTimes=frames, sourceLabel='A'),
             dict(startSeconds=.6, endSeconds=.8, frameTimes=frames[-3:], sourceLabel='A')]
    results = observed_visible_speech(turns, [dict(label='A', sourceObjectId='a')], frames,
                                      candidates=[(.08, .35), (.58, .85)])
    assert [turn['start'] for turn in results] == [.6]


@pytest.mark.parametrize(('audio', 'visible', 'expected'), [
    ((10.7, 11.5), (10.65, 11.3), (10.7, 11.5)),
    ((2.68, 13.04), (7.208, 8.333), None),
    ((2.68, 13.04), (7.0, 8.5), None),
    ((2.68, 13.04), (7.0, 8.501), (7.0, 8.501)),
    ((3, 5), (3.25, 4.751), (3.25, 4.751)),
    ((3, 5), (3.25, 4.75), (3, 5)),
    ((3, 4.5), (3.25, 4.25), (3, 4.5)),
    ((3, 5), (3, 4), None),
    ((3, 4), (3, 3.5), None),
    ((3, 4), (3, 3.501), (3, 4)),
    ((3, 4), (2, 3.2), None),
    ((3, 4), (4, 5), None),
])
def test_visible_speech_overlap_uses_the_audio_bounds_only_for_a_short_majority(audio, visible, expected):
    start, end = visible
    cue, = intersect_dialogue_timeline([audio], [dict(start=start, end=end, sourceLabel='B', sourceObjectId='woman')])
    assert (cue['start'], cue['end']) == (expected if expected is not None else audio)
    assert cue['status'] == ('onscreen' if expected is not None else 'preserve_source')
    assert cue['sourceObjectId'] == ('woman' if expected is not None else None)


def test_visible_speech_does_not_add_interrupted_turns_or_assign_two_speakers_to_one_time():
    def turn(start, end, label):
        return dict(start=start, end=end, sourceLabel=label, sourceObjectId=label)

    assert intersect_dialogue_timeline([(0, 5)], [turn(0, .6, 'A'), turn(2, 2.6, 'A')])[0]['status'] == 'preserve_source'
    assert intersect_dialogue_timeline([(0, 5)], [turn(0, 1.6, 'A'), turn(1, 1.5, 'B')])[0]['status'] == 'preserve_source'
    assert [cue['sourceLabel'] for cue in intersect_dialogue_timeline(
        [(0, 5)], [turn(0, 1.6, 'A'), turn(2, 3.6, 'B')])] == ['A', 'B']


def test_dialogue_evidence_keeps_music_and_offscreen_speech_off_the_visible_cast():
    windows = dialogue_review_windows([(2.68, 13.04)])
    assert len(windows) == 6
    assert windows[0]['start'] == 2.68 and windows[-1]['end'] == 13.04
    assert all(w['end'] - w['start'] <= 2 for w in windows)
    assert all(w['needsAudioConfirmation'] for w in windows)
    samples = {w['windowId']: [round(w['start'] + offset, 3)
                               for offset in (.15, .45, .75, 1.05, 1.35)] for w in windows}
    mappings = [dict(label='A', sourceObjectId='man'), dict(label='B', sourceObjectId='woman')]
    assignments = [
        dict(windowId=1, sourceLabel='A', visualEvidence='speaking', frameTimes=samples[1][:1]),
        dict(windowId=2, sourceLabel='A', visualEvidence='speaking', frameTimes=samples[2], audioEvidence='no_dialogue'),
        dict(windowId=3, visualEvidence='quiet', frameTimes=samples[3], audioEvidence='speech'),
        dict(windowId=4, visualEvidence='quiet', frameTimes=samples[4], audioEvidence='speech', offscreenEvidence='narration'),
        dict(windowId=5, sourceLabel='B', visualEvidence='speaking', frameTimes=samples[5], audioEvidence='speech'),
    ]
    timeline = checked_dialogue_timeline(windows, assignments, mappings, samples, heard_audio=True)
    assert [item['status'] for item in timeline] == [
        'uncertain', 'uncertain', 'speech_unassigned', 'offscreen', 'onscreen', 'uncertain']
    assert [item['sourceObjectId'] for item in timeline] == [None, None, None, None, 'woman', None]
    visual_only = checked_dialogue_timeline(windows, assignments, mappings, samples)
    assert visual_only[3]['status'] == 'quiet_on_screen'
    assert visual_only[4]['status'] == 'uncertain'
    short = dialogue_review_windows([(10.70, 11.50)])
    matching = [10.8, 11, 11.2, 11.4]
    female = dict(windowId=1, sourceLabel='[B]', visualEvidence='speaking', frameTimes=matching)
    assert checked_dialogue_timeline(short, [female], mappings, {1: matching})[0]['sourceObjectId'] == 'woman'
    assert visual_action('[A]看向右侧，随后张嘴说话，[B]从他身后向左走。') == '[A]看向右侧，[B]从他身后向左走'


@pytest.mark.anyio
async def test_h3_writer_cannot_add_a_speaker_to_a_quiet_window():
    quiet = 'From 2.68s until 4.41s, keep the original quiet expressions.'
    draft = '\n'.join((
        'subject_definitions: <Subject 1> is the actor.',
        'summary: Replace <Subject 1> in place.',
        'retention_analysis: Preserve the original camera.',
        'detailed_description:', quiet,
        'overall_soundscape: Preserve the original audio.',
        'non_diegetic_music: Keep the existing score.',
    ))
    attempts = []

    async def complete(request):
        attempts.append(request.messages[0]['content'][0]['text'])
        if len(attempts) == 1:
            return draft.replace(quiet, quiet + '\n<Subject 1> starts speaking.')
        return draft

    result = await rewrite_h3_prompt(None, draft, 'en', '', (), 100_000, complete=complete, checked_dialogue=True)
    assert result == draft
    assert len(attempts) == 2
    assert 'Keep speech actions only in the supplied verified lines' in attempts[1]
